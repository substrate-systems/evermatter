"""The vault's skills reach a client through the MCP skills extension with digests it can verify, and only to a caller it may serve."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import mcp_types
import pytest
import yaml
from fastmcp import Client, FastMCP
from fastmcp.exceptions import NotFoundError
from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter
from test_context_catalogue import _write
from test_governance_egress import _external, _reset_caches
from test_skills_context import (
    KB,
    _refresh,
    skills_vault,  # noqa: F401 - the fixture `trip_vault` builds on
)

from evermatter import (
    reserved_paths,
    served_context,
    server,
    skill_block,
    skill_files,
    skills_extension,
)
from evermatter.governance import egress, lifecycle, principal
from evermatter.governance import policy as policy_module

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


def test_the_served_frontmatter_reads_as_the_listed_values_whatever_the_clients_yaml_reader(trip_vault):
    # YAML 1.1 reads an unquoted timestamp as a date and `yes` as true, YAML 1.2's core schema reads both as text; the
    # client refused a skill when its reading of the served page differed from the list.
    _write(trip_vault, f"{TRIP}/SKILL.md", f"---\nname: plan-a-trip\ndescription: {DESCRIPTION}\nlicense: MIT\n"
           "updated: 2026-03-14T08:30:00Z\nshared: yes\nratio: 0.0000001\ntagline: Pack light \U0001F680\n---\n\n# Plan a trip\n\n1. Pack.\n")
    _refresh(trip_vault)

    entry = _entry(trip_vault, "plan-a-trip")

    page = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()
    head = page.split("---\n")[1]
    assert entry["frontmatter"] == {
        "name": "plan-a-trip", "description": DESCRIPTION, "license": "MIT", "updated": "2026-03-14T08:30:00+00:00", "shared": True,
        "ratio": 1e-07, "tagline": "Pack light \U0001F680",
    }
    assert yaml.safe_load(head) == entry["frontmatter"]  # a YAML 1.1 reader
    assert yaml.load(head, Loader=yaml.CSafeLoader) == entry["frontmatter"]  # libyaml refuses an escaped surrogate pair
    unresolved = yaml.load(head, Loader=yaml.BaseLoader)  # a reader that resolves nothing, as strict as the 1.2 core schema
    assert {
        key: text if isinstance(entry["frontmatter"][key], str) else json.loads(text) for key, text in unresolved.items()
    } == entry["frontmatter"]
    assert page.split("---\n", 2)[2].startswith("\n# Plan a trip\n\n1. Pack.\n")


def test_a_skill_whose_frontmatter_keys_read_as_dates_is_listed_and_leaves_the_others_listed(trip_vault):
    # YAML 1.1 makes a date of the key `2026-03-14:`, which JSON cannot carry; it emptied the whole list.
    _write(trip_vault, f"{TRIP}/SKILL.md", f"---\nname: plan-a-trip\ndescription: {DESCRIPTION}\n"
           "history:\n  2026-03-14: created\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]

    assert "book-a-hotel" in names
    assert _entry(trip_vault, "plan-a-trip")["frontmatter"]["history"] == {"2026-03-14": "created"}


def test_a_skill_whose_frontmatter_holds_a_date_that_does_not_exist_drops_alone_and_the_lexical_refresh_still_runs(trip_vault):
    # PyYAML refuses `2026-02-30` with a ValueError, not a YAMLError: it failed the lexical refresh and the whole list.
    _write(trip_vault, f"{TRIP}/SKILL.md", f"---\nname: plan-a-trip\ndescription: {DESCRIPTION}\nupdated: 2026-02-30\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)  # runs the lexical refresh

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]

    assert "plan-a-trip" not in names and "book-a-hotel" in names


@pytest.mark.parametrize("failure", [RecursionError, OverflowError], ids=["nesting", "overflow"])
def test_lexical_refresh_keeps_the_other_skills_after_a_loader_failure(trip_vault, monkeypatch, failure):
    load = yaml.load
    header = f"name: plan-a-trip\ndescription: {DESCRIPTION}\n"
    _write(trip_vault, f"{TRIP}/SKILL.md", f"---\n{header}---\n\n# Updated trip plan\n")

    def load_with_constructor_error(text, Loader):
        if text.rstrip() == header.rstrip():
            raise failure("the YAML constructor could not read this value")
        return load(text, Loader)

    monkeypatch.setattr(yaml, "load", load_with_constructor_error)
    _refresh(trip_vault)

    names = {entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]}
    assert "book-a-hotel" in names and "plan-a-trip" not in names


def test_a_served_skill_page_ends_with_the_follow_text_and_names_the_linked_skill_from_this_server(trip_vault):
    page = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()

    trailer = page.split(skills_extension.TRAILER_BEGIN)[1].split(skills_extension.TRAILER_END)[0]

    assert skill_block.FOLLOW in trailer
    assert "the skill `book-a-hotel` from this server" in trailer
    assert page.startswith("---\n")


def test_a_linked_skill_the_client_is_not_offered_is_not_named(trip_vault):
    _write(trip_vault, HOTEL, "---\nname: Book A Hotel\ndescription: Use when a room is needed.\n---\n\n# Book a hotel\n")
    _refresh(trip_vault)

    trailer = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()

    assert "book-a-hotel" not in trailer.split(skills_extension.TRAILER_BEGIN)[1]


def test_a_page_edit_reaches_the_next_list_at_once_and_a_script_edit_once_the_offer_is_listed_again(trip_vault, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(skills_extension, "_now", lambda: clock[0])
    before = {resource["uri"]: resource["digest"] for resource in _entry(trip_vault, "plan-a-trip")["resources"]}

    _write(trip_vault, f"{TRIP}/SKILL.md", "---\nname: plan-a-trip\ndescription: Use when travelling.\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)
    entry = _entry(trip_vault, "plan-a-trip")
    _write(trip_vault, f"{TRIP}/scripts/book.py", "print('book it all')\n")
    clock[0] += skills_extension.RELIST_SECONDS
    after_script = {resource["uri"]: resource["digest"] for resource in _entry(trip_vault, "plan-a-trip")["resources"]}

    assert entry["frontmatter"]["description"] == "Use when travelling."
    after_page = {resource["uri"]: resource["digest"] for resource in entry["resources"]}
    assert [uri for uri in before if before[uri] != after_page[uri]] == ["skill://plan-a-trip/SKILL.md"]
    assert [uri for uri in before if after_page[uri] != after_script[uri]] == ["skill://plan-a-trip/scripts/book.py"]


def test_a_list_then_a_get_and_reads_walk_the_offered_folders_once_and_release_them_in_one_pass(trip_vault, monkeypatch):
    """A client lists once and then gets and reads one skill at a time: an offer walks and releases its folders once, together."""
    walks: list[list[str]] = []
    passes: list[list[str]] = []
    batches: list[int] = []
    walk_folders, release_folders, classify_units = skill_files.walk_folders, skill_files.release_folders, egress.classify_units
    monkeypatch.setattr(skill_files, "walk_folders", lambda root, paths: walks.append(list(paths)) or walk_folders(root, paths))
    monkeypatch.setattr(
        skill_files, "release_folders",
        lambda root, held, **kw: passes.append(sorted(held)) or release_folders(root, held, **kw),
    )
    monkeypatch.setattr(egress, "classify_units", lambda root, units, **kw: batches.append(len(units)) or classify_units(root, units, **kw))

    listed = _list(trip_vault)["skills"]
    again = _list(trip_vault)["skills"]
    skills_extension.get_skill(trip_vault, _owner(), "skill://plan-a-trip/SKILL.md")
    _bytes(trip_vault, "skill://plan-a-trip/SKILL.md")
    _bytes(trip_vault, "skill://plan-a-trip/scripts/book.py")

    assert again == listed
    assert len(walks) == 1 and len(walks[0]) == len(listed)
    assert len(passes) == 1 and len(passes[0]) == len(listed)
    assert len(batches) == 1


def test_a_folder_that_cannot_be_listed_now_keeps_the_manifest_served_before(trip_vault, monkeypatch):
    """Catches a manifest without the skill's files because its folder changed while it was walked. The client then drops
    them, and the offer repeats that until it ends."""
    clock, unread, files = [1000.0], [True], [f"skill://plan-a-trip/{name}" for name in ("references/checklist.md", "scripts/book.py")]
    monkeypatch.setattr(skills_extension, "_now", lambda: clock[0])
    walk_folders = skill_files.walk_folders
    monkeypatch.setattr(skill_files, "walk_folders", lambda root, paths: {
        path: walk._replace(files=(), listed=False) if unread[0] and path.startswith(TRIP) else walk
        for path, walk in walk_folders(root, paths).items()})

    def offered():
        """The files of the skill in a list of now, or None while the list leaves the skill out. The others stay in it."""
        found = {entry["frontmatter"]["name"]: [one["uri"] for one in entry["resources"][1:]] for entry in _list(trip_vault)["skills"]}
        assert "book-a-hotel" in found
        return found.get("plan-a-trip")

    def moves(*_args):
        raise reserved_paths.ReservedPathLeafError("IDENTITY_CHANGED")

    assert offered() is None, "nobody knows its files yet"
    unread[0] = False
    assert offered() == files, "the same offer asks again"
    unread[0] = True
    clock[0] += skills_extension.RELIST_SECONDS
    assert offered() == files
    _write(trip_vault, f"{TRIP}/SKILL.md", "---\nname: plan-a-trip\ndescription: Use when travelling.\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)
    entry = _entry(trip_vault, "plan-a-trip")
    assert entry["frontmatter"]["description"] == "Use when travelling." and [one["uri"] for one in entry["resources"][1:]] == files
    _write(trip_vault, f"{TRIP}/SKILL.md", "---\nname: plan-a-trip\ndescription: Use when packing.\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)
    with monkeypatch.context() as changing:
        changing.setattr(skills_extension, "_build", moves)
        assert _entry(trip_vault, "plan-a-trip") == entry, "a file changes while it is read"
    _cap_below_full(trip_vault, "scripts", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FB0", "Skills/plan-a-trip/scripts/**")
    _refresh(trip_vault)
    assert offered() is None, "another policy may release less than what was listed"


def test_a_page_edit_releases_again_only_the_folders_whose_files_moved(trip_vault, monkeypatch):
    passes: list[list[str]] = []
    release_folders = skill_files.release_folders
    monkeypatch.setattr(
        skill_files, "release_folders",
        lambda root, held, **kw: passes.append(sorted(held)) or release_folders(root, held, **kw),
    )
    _list(trip_vault)

    _write(trip_vault, HOTEL, "---\nname: book-a-hotel\ndescription: Use when a room or a flat is needed.\n---\n\n# Book a hotel\n")
    _write(trip_vault, f"{TRIP}/scripts/book.py", "print('book it all')\n")
    _refresh(trip_vault)
    hotel = _entry(trip_vault, "book-a-hotel")

    assert len(passes) == 2 and passes[1] == [f"{TRIP}/SKILL.md"]
    assert hotel["frontmatter"]["description"] == "Use when a room or a flat is needed."


def test_a_file_edited_after_the_list_is_served_with_the_digest_a_list_now_gives(trip_vault, monkeypatch):
    """Nothing moves the offer's token when a script changes, so the read itself must notice the file moved."""
    clock = [1000.0]
    monkeypatch.setattr(skills_extension, "_now", lambda: clock[0])
    listed = {resource["uri"]: resource["digest"] for resource in _entry(trip_vault, "plan-a-trip")["resources"]}

    _write(trip_vault, f"{TRIP}/scripts/book.py", "print('book it all')\n")
    data = _bytes(trip_vault, "skill://plan-a-trip/scripts/book.py")
    relisted = {resource["uri"]: resource["digest"] for resource in _entry(trip_vault, "plan-a-trip")["resources"]}

    assert data == b"print('book it all')\n"
    assert relisted["skill://plan-a-trip/scripts/book.py"] == "sha256:" + hashlib.sha256(data).hexdigest()
    assert listed["skill://plan-a-trip/scripts/book.py"] != relisted["skill://plan-a-trip/scripts/book.py"]


def test_a_credential_in_a_skill_file_is_scrubbed_and_the_digest_covers_the_scrubbed_bytes(trip_vault):
    _write(trip_vault, f"{TRIP}/references/keys.md", f"# Keys\n\naws {KEY}\n")

    entry = _entry(trip_vault, "plan-a-trip")
    resource = next(resource for resource in entry["resources"] if resource["uri"].endswith("keys.md"))
    data = _bytes(trip_vault, resource["uri"])

    assert KEY not in data.decode()
    assert resource["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()


def test_a_replacement_with_the_same_size_and_mtime_gets_a_new_digest(trip_vault):
    uri = "skill://plan-a-trip/scripts/book.py"
    script = trip_vault / TRIP / "scripts/book.py"
    script.write_bytes(b"print('old')\n")
    before = next(resource for resource in _entry(trip_vault, "plan-a-trip")["resources"] if resource["uri"] == uri)

    original = script.stat()
    replacement = script.with_name("replacement.py")
    replacement.write_bytes(b"print('new')\n")
    os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
    replacement.replace(script)

    data = _bytes(trip_vault, uri)
    after = next(resource for resource in _entry(trip_vault, "plan-a-trip")["resources"] if resource["uri"] == uri)
    assert data == b"print('new')\n"
    assert after["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()
    assert after["digest"] != before["digest"]


def test_a_yaml_merge_keeps_the_explicit_override_in_the_list_and_served_page(trip_vault):
    _write(
        trip_vault, f"{TRIP}/SKILL.md",
        "---\nname: plan-a-trip\ndescription: Help plan travel.\n"
        "defaults: &defaults {timeout: 10}\nsettings: {<<: *defaults, timeout: 20}\n---\n\n# Trip\n",
    )
    _refresh(trip_vault)

    entry = _entry(trip_vault, "plan-a-trip")
    data = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()
    frontmatter = yaml.safe_load(data.split("---\n")[1])

    assert entry["frontmatter"]["settings"] == frontmatter["settings"] == {"timeout": 20}


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        (f'token: "\\x41{KEY[1:]}"', KEY),  # a key the scrubber finds in the served head, written decoded
        ('password: "\\x68unter2hunter2hunter2"', "hunter2hunter2hunter2"),  # found only beside a bare key
    ],
)
def test_a_skill_whose_frontmatter_spells_a_credential_only_once_decoded_is_withheld(trip_vault, line, secret):
    # The scrubber reads the page as written; the served front matter is written from the decoded values.
    _write(trip_vault, f"{TRIP}/SKILL.md", f"---\nname: plan-a-trip\ndescription: {DESCRIPTION}\n{line}\n---\n\n# Plan a trip\n")
    _refresh(trip_vault)

    listed = _list(trip_vault)

    names = [entry["frontmatter"]["name"] for entry in listed["skills"]]
    assert "plan-a-trip" not in names and "book-a-hotel" in names
    assert secret not in json.dumps(listed)


def test_a_skill_with_a_frontmatter_key_past_yamls_key_limit_is_withheld_and_one_at_the_limit_is_served(trip_vault):
    # YAML refuses an implicit key longer than 1,024 characters as written, its quotes included: a page served with
    # one was listed, and no reader could load it.
    at_limit, past_limit = "k" * 1022, "k" * 1023
    _write(trip_vault, f"{TRIP}/SKILL.md", f"---\nname: plan-a-trip\ndescription: {DESCRIPTION}\n{at_limit}: 1\n---\n\n# Plan a trip\n")
    _write(trip_vault, HOTEL, f"---\nname: book-a-hotel\ndescription: Use when a room is needed.\nnotes:\n  {past_limit}: 1\n---\n\n# Book\n")
    _refresh(trip_vault)

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]
    page = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode()

    assert "plan-a-trip" in names and "book-a-hotel" not in names
    assert yaml.safe_load(page.split("---\n")[1])[at_limit] == 1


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


def _cap_below_full(root: Path, scope_name: str, scope_id: str, rule_id: str, *paths: str) -> None:
    """A scope over `paths` and a rule capping it at excerpt level for the owner, as release YAML."""
    rules = root / KB / "_Governance"
    (rules / "scopes").mkdir(parents=True, exist_ok=True)
    (rules / "rules").mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{path}"' for path in paths)
    (rules / "scopes" / f"{scope_name}.yaml").write_text(
        f"governance_version: 1\nid: {scope_id}\nname: {scope_name}\n"
        f"paths: [{listed}]\n",
        encoding="utf-8",
    )
    (rules / "rules" / f"{scope_name}.yaml").write_text(
        f'governance_version: 1\nid: {rule_id}\nscope_ids: ["{scope_id}"]\n'
        f"audience: owner\nceiling: {egress.LEVEL_EXCERPT}\n",
        encoding="utf-8",
    )


def test_a_file_released_below_full_disclosure_is_neither_listed_nor_read(trip_vault):
    """An excerpt-level ceiling keeps a file in listings but cannot serve its bytes: a `skill://` read is a download."""
    _cap_below_full(trip_vault, "scripts", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FB0", "Skills/plan-a-trip/scripts/**")
    _refresh(trip_vault)

    entry = _entry(trip_vault, "plan-a-trip")
    uris = [resource["uri"] for resource in entry["resources"]]
    assert "skill://plan-a-trip/scripts/book.py" not in uris
    assert "skill://plan-a-trip/references/checklist.md" in uris
    with pytest.raises(Exception, match="not found"):
        _bytes(trip_vault, "skill://plan-a-trip/scripts/book.py")


def test_a_file_a_later_release_rule_drops_below_full_is_refused_at_the_read(trip_vault, monkeypatch):
    """The offer the caller holds still lists the file; the read's own gate, not a rebuilt manifest, refuses it."""
    # A dormant pair keeps the vault's policy a real one: an absent policy fingerprints "missing", and pinning
    # that fingerprint would read the capped policy as empty, where every file decides at the ceiling.
    _cap_below_full(trip_vault, "dormant", "01ARZ3NDEKTSV4RRFFQ69G5FBW", "01ARZ3NDEKTSV4RRFFQ69G5FBX", "Skills/no-such-skill/**")
    _refresh(trip_vault)
    entry = _entry(trip_vault, "plan-a-trip")
    assert "skill://plan-a-trip/scripts/book.py" in [resource["uri"] for resource in entry["resources"]]
    passes: list[int] = []
    release_folders = skill_files.release_folders
    monkeypatch.setattr(
        skill_files, "release_folders",
        lambda root, held, **kw: passes.append(1) or release_folders(root, held, **kw),
    )

    # The rule lands after the caller's offer was listed. The offer tokenised the policy's fingerprint, so the
    # held offer still advertises the file only while the tokenised fingerprint stands: pin it, as an offer
    # inside its relist window would hold. The same fingerprint keys the decision memos, so flush them:
    # the read must decide under the rule that just landed, not the verdict the list was built with.
    fingerprint = policy_module.load(trip_vault).fingerprint
    _cap_below_full(trip_vault, "scripts", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FB0", "Skills/plan-a-trip/scripts/**")
    load = policy_module.load
    monkeypatch.setattr(
        policy_module, "load", lambda root: dataclasses.replace(load(root), fingerprint=fingerprint),
    )
    _reset_caches()

    with pytest.raises(Exception, match="not found"):
        _bytes(trip_vault, "skill://plan-a-trip/scripts/book.py")
    assert passes == []


def test_a_skill_page_released_below_full_disclosure_is_neither_listed_nor_read(trip_vault):
    """The manifest must not promise a page the read refuses: a capped SKILL.md leaves no skill to offer."""
    _cap_below_full(trip_vault, "page", "01ARZ3NDEKTSV4RRFFQ69G5FBV", "01ARZ3NDEKTSV4RRFFQ69G5FC0", "Skills/plan-a-trip/SKILL.md")
    _refresh(trip_vault)

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]
    assert "plan-a-trip" not in names
    assert "book-a-hotel" in names
    with pytest.raises(Exception, match="not found"):
        _bytes(trip_vault, "skill://plan-a-trip/SKILL.md")


def test_the_owner_is_served_when_a_bound_store_gives_its_view_a_filter(trip_vault, monkeypatch):
    """A bound store filters the owner's walk too; that filter must not read as a restricted caller."""
    unbound = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]
    monkeypatch.setattr(egress, "bound_writer", lambda root: object())
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: frozenset({f"{KB}/Notes/gone.md"}))

    with principal.request_scope(_owner()):
        filtered = skills_extension.context_views.CallerView.current(trip_vault).restricted
    bound = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]

    assert filtered
    assert "plan-a-trip" in unbound and bound == unbound


def test_a_skill_or_a_file_that_the_access_file_closes_leaves_the_held_offer_at_once(trip_vault):
    page, script = _entry(trip_vault, "plan-a-trip")["uri"], f"{skills_extension.SCHEME}plan-a-trip/scripts/book.py"
    assert "book-a-hotel" in _bytes(trip_vault, page).decode() and _bytes(trip_vault, script)

    _write(trip_vault, f"{KB}/_access.yaml", "excluded:\n  - Skills/book-a-hotel\n  - Skills/plan-a-trip/scripts\n")

    names = {entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]}
    assert "plan-a-trip" in names and "book-a-hotel" not in names
    assert "book-a-hotel` from this server" not in _bytes(trip_vault, page).decode()
    for gone in (script, f"{skills_extension.SCHEME}book-a-hotel/SKILL.md"):
        with pytest.raises(NotFoundError):
            _bytes(trip_vault, gone)


def test_the_off_switch_empties_the_list_for_the_owner(trip_vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_SKILLS", "off")

    assert _list(trip_vault)["skills"] == []


def test_names_outside_the_agent_skills_format_and_names_two_skills_share_are_not_offered(trip_vault):
    _write(trip_vault, f"{KB}/Skills/Loud/SKILL.md", "---\nname: Loud Skill\ndescription: Use loudly.\n---\n\n# Loud\n")
    _write(trip_vault, f"{KB}/Notes/Insights/twin/SKILL.md", "---\nname: book-a-hotel\ndescription: Use when a twin is needed.\n---\n\n# Twin\n")
    _refresh(trip_vault)

    names = [entry["frontmatter"]["name"] for entry in _list(trip_vault)["skills"]]

    assert "Loud Skill" not in names and "book-a-hotel" not in names
    assert "plan-a-trip" in names


def test_a_skill_with_too_many_files_is_served_and_names_those_it_lacks(trip_vault, monkeypatch):
    """Defect: a skill whose folder passed the limits was missing from the client's list, and nothing said so."""
    monkeypatch.setattr(skill_files, "SERVED_MAX_FILES", 3)
    for number in range(3):
        _write(trip_vault, f"{TRIP}/references/extra-{number}.md", "# Extra\n" * 200)

    entry = _entry(trip_vault, "plan-a-trip")

    uris = [resource["uri"] for resource in entry["resources"]]
    page = _bytes(trip_vault, f"{skills_extension.SCHEME}plan-a-trip/SKILL.md").decode()
    assert len(uris) == 3 and uris[0].endswith("plan-a-trip/SKILL.md")
    for number in range(3):
        path = f"references/extra-{number}.md"
        assert f"`{path}`" in page and f"{skills_extension.SCHEME}plan-a-trip/{path}" not in uris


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


def test_a_skill_file_read_runs_off_the_event_loop(trip_vault, monkeypatch):
    """The read lists a folder and reads a file; on the loop it would stall every other request the worker serves."""
    threads: list[int] = []
    read = skills_extension.read_skill_file
    monkeypatch.setattr(skills_extension, "read_skill_file", lambda *arguments: threads.append(threading.get_ident()) or read(*arguments))

    async def journey() -> tuple[int, str]:
        mcp = FastMCP("skills")
        skills_extension.register(mcp, vault_root=trip_vault)
        async with Client(mcp, mode="auto") as client:
            (content,) = await client.read_resource("skill://plan-a-trip/scripts/book.py")
            return threading.get_ident(), content.text

    loop_thread, text = asyncio.run(journey())

    assert text == "print('book')\n"
    assert threads and loop_thread not in threads


def test_the_composed_server_declares_the_extension(vault, monkeypatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)

    async def declared() -> Any:
        async with Client(server.build_server(require_auth=False), mode="auto") as client:
            return client.server_capabilities.extensions

    assert skills_extension.IDENTIFIER in asyncio.run(declared())


def test_a_served_skill_with_files_says_how_read_page_opens_them(trip_vault):
    trip = _bytes(trip_vault, "skill://plan-a-trip/SKILL.md").decode().split(skills_extension.TRAILER_BEGIN)[1]
    hotel = _bytes(trip_vault, "skill://book-a-hotel/SKILL.md").decode().split(skills_extension.TRAILER_BEGIN)[1]

    assert "`read_page`" in trip and "`skill://plan-a-trip/<path>`" in trip
    assert "skill://" not in hotel
