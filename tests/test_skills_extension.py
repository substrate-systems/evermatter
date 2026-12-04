"""The vault's skills reach a client through the MCP skills extension with digests it can verify, and only to a caller it may serve."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import mcp_types
import pytest
import yaml
from fastmcp import Client, FastMCP
from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter
from test_context_catalogue import _write
from test_governance_egress import _external
from test_skills_context import (
    KB,
    _refresh,
    skills_vault,  # noqa: F401 - the fixture `trip_vault` builds on
)

from exomem import served_context, server, skill_block, skills_extension
from exomem.governance import principal

TRIP = f"{KB}/Skills/plan-a-trip"
HOTEL = f"{KB}/Skills/book-a-hotel/SKILL.md"
KEY = "AKIA" + "IOSFODNN7EXAMPLE"
DESCRIPTION = "Use when planning a trip. Ask for the dates first, then the budget."


def _trip(root: Path, body: str = "1. Check [[references/checklist]].\n2. Run [[Skills/book-a-hotel/SKILL]].\n") -> None:
    _write(root, f"{TRIP}/SKILL.md", f"---\nname: plan-a-trip\ndescription: {DESCRIPTION}\nlicense: MIT\n---\n\n# Plan a trip\n\n{body}")
    _write(root, f"{TRIP}/references/checklist.md", "# Checklist\n\n- passport\n")
    _write(root, f"{TRIP}/scripts/book.py", "print('book')\n")
    _write(root, HOTEL, "---\nname: book-a-hotel\ndescription: Use when a room is needed.\n---\n\n# Book a hotel\n\n1. Book.\n")


@pytest.fixture
def trip_vault(skills_vault):
    _trip(skills_vault)
    _refresh(skills_vault)
    return skills_vault


def _owner() -> principal.RequestPrincipal:
    return principal.owner_principal(surface="library")


def _list(root: Path, who=None, cursor: str | None = None) -> dict[str, Any]:
    return skills_extension.list_skills(root, who or _owner(), cursor)


def _entry(root: Path, name: str, who=None) -> dict[str, Any]:
    (entry,) = [entry for entry in _list(root, who)["skills"] if entry["frontmatter"]["name"] == name]
    return entry


def _bytes(root: Path, uri: str) -> bytes:
    name, _, path = uri.removeprefix(skills_extension.SCHEME).partition("/")
    with principal.request_scope(_owner()):
        (content,) = skills_extension.read_skill_file(root, _owner(), name, path).contents
    return content.content if isinstance(content.content, bytes) else content.content.encode()


def test_every_file_a_client_reads_matches_the_digest_and_size_it_was_told(trip_vault):
    entry = _entry(trip_vault, "plan-a-trip")

    served = {resource["uri"]: _bytes(trip_vault, resource["uri"]) for resource in entry["resources"]}

    assert [resource["uri"] for resource in entry["resources"]] == [
        "skill://plan-a-trip/SKILL.md", "skill://plan-a-trip/references/checklist.md", "skill://plan-a-trip/scripts/book.py",
    ]
    for resource in entry["resources"]:
        data = served[resource["uri"]]
        assert resource["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()
        assert resource["size"] == len(data)


def test_the_listed_frontmatter_is_the_served_pages_frontmatter_field_by_field(trip_vault):
    entry = _entry(trip_vault, "plan-a-trip")

    page = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()
    served_frontmatter = yaml.safe_load(page.split("---\n")[1])

    assert entry["frontmatter"] == served_frontmatter == {"name": "plan-a-trip", "description": DESCRIPTION, "license": "MIT"}


def test_a_served_skill_page_ends_with_the_follow_text_and_names_the_linked_skill_from_this_server(trip_vault):
    page = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()

    trailer = page.split(skills_extension.TRAILER_BEGIN)[1].split(skills_extension.TRAILER_END)[0]

    assert skill_block.FOLLOW in trailer
    assert "the skill `book-a-hotel` from this server" in trailer
    assert page.startswith("---\nname: plan-a-trip")


def test_a_linked_skill_the_client_is_not_offered_is_not_named(trip_vault):
    _write(trip_vault, HOTEL, "---\nname: Book A Hotel\ndescription: Use when a room is needed.\n---\n\n# Book a hotel\n")
    _refresh(trip_vault)

    trailer = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()

    assert "book-a-hotel" not in trailer.split(skills_extension.TRAILER_BEGIN)[1]


def test_an_edit_to_a_script_or_a_page_reaches_the_next_list_with_its_new_digest(trip_vault):
    before = {resource["uri"]: resource["digest"] for resource in _entry(trip_vault, "plan-a-trip")["resources"]}

    _write(trip_vault, f"{TRIP}/scripts/book.py", "print('book it all')\n")
    after_script = {resource["uri"]: resource["digest"] for resource in _entry(trip_vault, "plan-a-trip")["resources"]}
    _write(trip_vault, f"{TRIP}/SKILL.md", "---\nname: plan-a-trip\ndescription: Use when travelling.\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)
    entry = _entry(trip_vault, "plan-a-trip")

    changed = [uri for uri in before if before[uri] != after_script[uri]]
    assert changed == ["skill://plan-a-trip/scripts/book.py"]
    assert entry["frontmatter"]["description"] == "Use when travelling."
    assert {resource["uri"]: resource["digest"] for resource in entry["resources"]}["skill://plan-a-trip/SKILL.md"] != before["skill://plan-a-trip/SKILL.md"]


def test_a_credential_in_a_skill_file_is_scrubbed_and_the_digest_covers_the_scrubbed_bytes(trip_vault):
    _write(trip_vault, f"{TRIP}/references/keys.md", f"# Keys\n\naws {KEY}\n")

    entry = _entry(trip_vault, "plan-a-trip")
    resource = next(resource for resource in entry["resources"] if resource["uri"].endswith("keys.md"))
    data = _bytes(trip_vault, resource["uri"])

    assert KEY not in data.decode()
    assert resource["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()


def test_a_file_whose_name_needs_escaping_is_read_by_the_uri_its_manifest_gives(trip_vault):
    _write(trip_vault, f"{TRIP}/references/my notes.md", "# Notes\n")
    _write(trip_vault, f"{TRIP}/references/100%.md", "# Percent\n")

    async def journey() -> tuple[list[str], list[str]]:
        mcp = FastMCP("skills")
        skills_extension.register(mcp, vault_root=trip_vault)
        async with Client(mcp, mode="auto") as client:
            request = mcp_types.Request(method="skills/list", params={})
            listed = await client.session.send_request(request, TypeAdapter(dict[str, Any]))
            entry = next(entry for entry in listed["skills"] if entry["frontmatter"]["name"] == "plan-a-trip")
            uris = [resource["uri"] for resource in entry["resources"] if "notes" in resource["uri"] or "100" in resource["uri"]]
            return uris, [(await client.read_resource(uri))[0].text for uri in uris]

    uris, texts = asyncio.run(journey())

    assert uris == ["skill://plan-a-trip/references/100%25.md", "skill://plan-a-trip/references/my%20notes.md"]
    assert texts == ["# Percent\n", "# Notes\n"]


def test_a_caller_with_a_restricted_view_is_offered_no_skill_and_cannot_read_one(trip_vault):
    with principal.request_scope(_external()):
        listed = _list(trip_vault, _external())
        with pytest.raises(MCPError) as refused:
            skills_extension.get_skill(trip_vault, _external(), "skill://plan-a-trip/SKILL.md")
        with pytest.raises(Exception, match="not found"):
            skills_extension.read_skill_file(trip_vault, _external(), "plan-a-trip", "scripts/book.py")

    assert listed["skills"] == []
    assert refused.value.error.code == mcp_types.INVALID_PARAMS


def test_the_off_switch_empties_the_list_for_the_owner(trip_vault, monkeypatch):
    monkeypatch.setenv("EXOMEM_ACTIVATION_SKILLS", "off")

    assert _list(trip_vault)["skills"] == []


def test_names_outside_the_agent_skills_format_and_names_two_skills_share_are_not_offered(trip_vault):
    _write(trip_vault, f"{KB}/Skills/Loud/SKILL.md", "---\nname: Loud Skill\ndescription: Use loudly.\n---\n\n# Loud\n")
    _write(trip_vault, f"{KB}/Notes/Insights/twin/SKILL.md", "---\nname: book-a-hotel\ndescription: Use when a twin is needed.\n---\n\n# Twin\n")
    _refresh(trip_vault)

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]

    assert "Loud Skill" not in names and "book-a-hotel" not in names
    assert "plan-a-trip" in names


def test_a_skill_whose_manifest_would_pass_the_limit_is_not_offered_and_the_others_are(trip_vault, monkeypatch):
    monkeypatch.setattr(skills_extension, "MAX_RESOURCES", 3)
    for number in range(3):
        _write(trip_vault, f"{TRIP}/references/extra-{number}.md", "# Extra\n")

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]

    assert "plan-a-trip" not in names and "book-a-hotel" in names


def test_the_list_pages_by_name_with_a_cursor_that_loses_and_repeats_no_skill(trip_vault, monkeypatch):
    monkeypatch.setattr(skills_extension, "PAGE_SIZE", 2)
    names: list[str] = []
    cursor = None
    while True:
        page = _list(trip_vault, cursor=cursor)
        names += [entry["frontmatter"]["name"] for entry in page["skills"]]
        cursor = page.get("nextCursor")
        if cursor is None:
            break

    assert names == sorted(names) and len(names) == len(set(names))
    assert {"plan-a-trip", "book-a-hotel", "alpha", "mid", "zeta"} <= set(names)


def test_a_cursor_this_list_did_not_issue_is_an_invalid_param(trip_vault):
    with pytest.raises(MCPError) as refused:
        _list(trip_vault, cursor="not-a-cursor")

    assert refused.value.error.code == mcp_types.INVALID_PARAMS


def test_an_unknown_uri_or_a_file_uri_is_an_invalid_param_on_get(trip_vault):
    for target in ("skill://no-such-skill/SKILL.md", "skill://plan-a-trip/scripts/book.py", "https://example.com/SKILL.md"):
        with pytest.raises(MCPError) as refused:
            skills_extension.get_skill(trip_vault, _owner(), target)
        assert refused.value.error.code == mcp_types.INVALID_PARAMS


def _rows(root: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(served_context.sidecar_path(root))) as connection:
        return connection.execute("SELECT principal, ref FROM skill_invocations").fetchall()


def test_reading_a_skill_page_records_one_invocation_and_a_listing_or_a_file_read_records_none(trip_vault):
    entry = _entry(trip_vault, "plan-a-trip")
    _bytes(trip_vault, "skill://plan-a-trip/scripts/book.py")
    skills_extension.get_skill(trip_vault, _owner(), "skill://plan-a-trip/SKILL.md")
    assert not served_context.sidecar_path(trip_vault).exists() or _rows(trip_vault) == []

    _bytes(trip_vault, entry["uri"])

    assert _rows(trip_vault) == [(_owner().audience_id, f"{TRIP}/SKILL.md")]


def test_a_client_on_the_new_protocol_lists_and_reads_a_skill_over_the_wire_and_an_older_one_is_not_told_of_the_extension(trip_vault):
    async def journey(mode: str) -> tuple[Any, dict[str, Any] | None, bytes | None]:
        mcp = FastMCP("skills")
        skills_extension.register(mcp, vault_root=trip_vault)
        async with Client(mcp, mode=mode) as client:
            declared = client.server_capabilities.extensions
            if not declared:
                return declared, None, None
            request = mcp_types.Request(method="skills/list", params={})
            listed = await client.session.send_request(request, TypeAdapter(dict[str, Any]))
            (content,) = await client.read_resource("skill://plan-a-trip/scripts/book.py")
            # The client library's typed `Request` drops the `uri` of a method it does not know, so this sends the raw call.
            sent = {"method": "skills/get", "params": {"uri": "skill://plan-a-trip/SKILL.md"}}
            options: dict[str, Any] = {}
            client.session._stamp(sent, options)  # noqa: SLF001 - adds the protocol envelope a real client sends
            got = await client.session._dispatcher.send_raw_request("skills/get", sent["params"], options)  # noqa: SLF001
            assert got["skill"] in listed["skills"]
            return declared, listed, content.text.encode()

    declared, listed, script = asyncio.run(journey("auto"))
    older, none_listed, _ = asyncio.run(journey("legacy"))

    assert skills_extension.IDENTIFIER in declared
    entry = next(entry for entry in listed["skills"] if entry["frontmatter"]["name"] == "plan-a-trip")
    digest = next(item["digest"] for item in entry["resources"] if item["uri"].endswith("book.py"))
    assert digest == "sha256:" + hashlib.sha256(script).hexdigest()
    assert (listed["resultType"], listed["cacheScope"]) == ("complete", "private")
    assert not older and none_listed is None


def test_the_composed_server_declares_the_extension(vault, monkeypatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)

    async def declared() -> Any:
        async with Client(server.build_server(require_auth=False), mode="auto") as client:
            return client.server_capabilities.extensions

    assert skills_extension.IDENTIFIER in asyncio.run(declared())
