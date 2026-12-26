"""A file of a vault skill opens by the address its skill result gives, as a read of its vault path would."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from _public_call import public_call
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import prepare_vault
from _vault_backend import vault_backend as vault_backend
from fastmcp import Client
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import (
    cli_ops,
    commands,
    context_catalogue,
    page_names,
    server,
    skill_files,
    skills_extension,
)
from evermatter.governance import principal
from evermatter.working_set_runtime import DISABLED, UNAVAILABLE, WARMING
from evermatter.writer_lease import invoke_command

FOLDER = "Knowledge Base/Skills/plan-a-trip"
SKILL = f"{FOLDER}/SKILL.md"
CHECKLIST = f"{FOLDER}/references/checklist.md"
NAMED = f"{FOLDER}/references/packing list #2 (100%).md"
SCRIPT = f"{FOLDER}/scripts/book.py"
PICTURE = f"{FOLDER}/assets/map.png"
ELSEWHERE = "Knowledge Base/Notes/elsewhere.md"
REFERENCE = "skill://plan-a-trip/references/checklist.md"
UNKNOWN = (
    "skill://plan-a-trip/references/missing.md",
    "skill://no-such-skill",
    "skill://no-such-skill/SKILL.md",
    "skill://",
    "skill://plan-a-trip/../../Notes/elsewhere.md",
    "skill://plan-a-trip/%2e%2e/%2E%2E/Notes/elsewhere.md",
    "skill://plan-a-trip/references%2F..%2F..%2F..%2FNotes%2Felsewhere.md",
    "skill://plan-a-trip//etc/hostname",
    "skill://plan-a-trip/references/linked.md",
)


def _put(vault: Path, rel: str, data: str | bytes) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


@pytest.fixture
def trip(vault: Path, tmp_path: Path) -> Path:
    _put(vault, SKILL, "---\nname: plan-a-trip\ndescription: Use when planning a trip.\n---\n\n# Plan a trip\n\n1. Check [[references/checklist]].\n")
    _put(vault, CHECKLIST, "# Checklist\n\n- passport\n")
    _put(vault, NAMED, "# Packing\n\n- socks\n")
    _put(vault, SCRIPT, "print(1)\n")
    _put(vault, PICTURE, b"\x89PNG\r\n\x1a\n\xff\xfe\x00")
    _put(vault, ELSEWHERE, "# Elsewhere\n")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    (vault / FOLDER / "references" / "linked.md").symlink_to(outside)
    prepare_vault(vault)
    return vault


def _read(vault: Path, page: str, caller: Any = None, **options: Any) -> dict[str, Any]:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")
    with principal.request_scope(caller or principal.owner_principal(surface="library")):
        return invoke_command(command, vault, path=page, **options)


def _refusal(vault: Path, page: str, caller: Any = None) -> str:
    """The refusal of a read, with the page it was asked for blanked so two refusals compare."""
    with pytest.raises(ValueError) as refused:
        _read(vault, page, caller)
    return str(refused.value).replace(page, "<page>", 1)


def test_an_address_reads_what_the_files_vault_path_reads(trip: Path) -> None:
    for address, path in (
        (REFERENCE, CHECKLIST),
        ("skill://plan-a-trip", SKILL),
        ("skill://plan-a-trip/", SKILL),
        ("skill://plan-a-trip/SKILL.md", SKILL),
        # As the manifest writes it, and as the skill block lists it.
        (skills_extension.uri("plan-a-trip", "references/packing list #2 (100%).md"), NAMED),
        ("skill://plan-a-trip/references/packing list #2 (100%).md", NAMED),
        ("skill://plan-a-trip/scripts/book.py", SCRIPT),
    ):
        assert _read(trip, address) == _read(trip, path), address


def test_the_skill_page_read_by_its_address_lists_the_files_with_their_refs(trip: Path) -> None:
    files = {file["path"]: file for file in _read(trip, "skill://plan-a-trip")["skill"]["files"]}

    assert _read(trip, files["references/checklist.md"]["ref"]) == _read(trip, CHECKLIST)


def test_each_part_of_a_read_takes_the_address(trip: Path) -> None:
    def brief(page: str) -> object:
        try:
            return _read(trip, page, brief=True)
        except ValueError as refused:
            return str(refused)

    assert _read(trip, REFERENCE, units=True) == _read(trip, CHECKLIST, units=True)
    # A page without a stable id has no brief, by either name: the address names the page, not a topic to search.
    assert brief(REFERENCE) == brief(CHECKLIST)


def test_an_address_that_names_no_file_is_one_refusal(trip: Path) -> None:
    refusals = {address: _refusal(trip, address) for address in UNKNOWN}

    assert set(refusals.values()) == {refusals[UNKNOWN[0]]}, refusals
    refusal = refusals[UNKNOWN[0]]
    assert refusal.startswith("NOT_FOUND: no skill file was found at <page>.")
    assert "retry shortly" in refusal and "`skill://<skill name>` lists that skill's files" in refusal


def test_a_skill_that_waits_for_its_fold_is_refused_as_a_withheld_or_unknown_one_is(
    trip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unknown = _refusal(trip, "skill://no-such-skill/references/checklist.md")

    with monkeypatch.context() as behind:
        behind.setattr(
            context_catalogue.ContextCatalogue, "pending",
            lambda _catalogue: {SKILL: context_catalogue.PENDING_CHANGED},
        )
        waiting = _refusal(trip, REFERENCE)

    assert "passport" in _read(trip, REFERENCE)["body"]
    _withhold(trip, "Skills/plan-a-trip/**", ceiling=0)
    assert waiting == unknown == _refusal(trip, REFERENCE, _external())
    assert "retry shortly" in waiting


def test_an_address_never_waits_for_page_titles(trip: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def cold(*_args: Any, **_kwargs: Any) -> None:
        raise page_names.PageTitlesWarming()

    monkeypatch.setattr(page_names, "_default_resolver", cold)

    assert "passport" in _read(trip, REFERENCE)["body"]
    assert _refusal(trip, UNKNOWN[0]).startswith("NOT_FOUND: ")


def _not_ready(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    monkeypatch.setattr(context_catalogue, "ensure", lambda *_args, **_kwargs: (state, None, False))


def _answer(vault: Path, page: str, caller: Any = None) -> dict[str, Any]:
    """The public error block of a refused read."""
    with pytest.raises(Exception) as refused:
        _read(vault, page, caller)
    return cli_ops.public_refusal(refused.value)


def test_every_address_gets_one_retryable_answer_while_the_skill_list_is_not_ready(
    trip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cold(*_args: Any, **_kwargs: Any) -> None:
        raise page_names.PageTitlesWarming()

    monkeypatch.setattr(page_names, "_default_resolver", cold)
    _not_ready(monkeypatch, WARMING)

    answers = [_answer(trip, address) for address in (REFERENCE, *UNKNOWN)]
    answers.append(_answer(trip, REFERENCE, _external()))

    assert all(answer == answers[0] for answer in answers), answers
    assert answers[0]["code"] == "RETRIEVAL_INDEX_WARMING"
    assert answers[0]["message"] == "The skill list is not ready yet; retry shortly. Nothing was read."
    assert (answers[0]["site"], answers[0]["status"], answers[0]["retry_after_ms"]) == ("skill_list", "warming", 5000)
    # The vault path needs no skill list.
    assert "passport" in _read(trip, CHECKLIST)["body"]


def test_a_skill_list_that_cannot_be_read_is_not_promised_to_a_retry(
    trip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _not_ready(monkeypatch, UNAVAILABLE)

    answer = _answer(trip, REFERENCE)

    assert answer["code"] == "SKILL_LIST_UNAVAILABLE"
    assert "Search for the skill's name" in answer["message"] and "retry" not in answer["message"].casefold()
    assert answer == _answer(trip, UNKNOWN[1])


def test_a_folder_that_could_not_be_listed_reads_like_an_unknown_file(
    trip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unknown = _refusal(trip, UNKNOWN[0])
    walk = skill_files._walk
    monkeypatch.setattr(skill_files, "_walk", lambda *args, **options: walk(*args, **options)._replace(files=(), listed=False))

    assert _refusal(trip, REFERENCE) == unknown
    assert "retry shortly" in unknown


def test_a_switched_off_skill_list_reads_like_an_unknown_file(trip: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unknown = _refusal(trip, UNKNOWN[0])
    _not_ready(monkeypatch, DISABLED)

    assert _refusal(trip, REFERENCE) == unknown


def test_turning_vault_skills_off_leaves_an_address_naming_nothing(trip: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unknown = _refusal(trip, UNKNOWN[0])
    monkeypatch.setenv("EVERMATTER_ACTIVATION_SKILLS", "off")
    _not_ready(monkeypatch, WARMING)

    assert _refusal(trip, REFERENCE) == unknown


def test_a_picture_is_refused_with_what_to_do(trip: Path) -> None:
    address = "skill://plan-a-trip/assets/map.png"

    with pytest.raises(ValueError, match="^UNREADABLE: file is not UTF-8 text") as refused:
        _read(trip, address)

    assert address in str(refused.value) and "resource tool" in str(refused.value)


@pytest.mark.parametrize("level", [5, 6])
def test_a_restricted_caller_gets_what_the_vault_path_gives(trip: Path, level: int) -> None:
    _withhold(trip, "Skills/plan-a-trip/**", ceiling=level)

    for address, path in ((REFERENCE, CHECKLIST), ("skill://plan-a-trip", SKILL)):
        assert _read(trip, address, _external()) == _read(trip, path, _external()), address


@pytest.mark.parametrize("level", [0, 1, 3])
def test_a_withheld_skill_reads_as_one_that_does_not_exist(trip: Path, level: int) -> None:
    _withhold(trip, "Skills/plan-a-trip/**", ceiling=level)
    unknown = _refusal(trip, "skill://no-such-skill/SKILL.md", _external())

    for address in ("skill://plan-a-trip", REFERENCE, "skill://plan-a-trip/references/missing.md"):
        assert _refusal(trip, address, _external()) == unknown, address


@pytest.mark.parametrize("caller", [None, _external()], ids=["owner", "external"])
def test_a_skill_in_an_excluded_folder_reads_as_one_that_does_not_exist(trip: Path, caller: Any) -> None:
    unknown = _refusal(trip, "skill://no-such-skill/SKILL.md", caller)
    assert _read(trip, "skill://plan-a-trip", caller)["path"] == SKILL
    _put(trip, f"{SKILL.split('/')[0]}/_access.yaml", "excluded:\n  - Skills/plan-a-trip\n")

    for address in ("skill://plan-a-trip", "skill://plan-a-trip/SKILL.md", REFERENCE, "skill://plan-a-trip/references/missing.md"):
        assert _refusal(trip, address, caller) == unknown, address


def test_a_withheld_file_of_a_visible_skill_reads_as_one_that_does_not_exist(trip: Path) -> None:
    _withhold(trip, "Skills/plan-a-trip/references/checklist.md", ceiling=0)

    assert _read(trip, "skill://plan-a-trip", _external())["path"] == SKILL
    assert _refusal(trip, REFERENCE, _external()) == _refusal(trip, UNKNOWN[0], _external())


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_write_given_an_address_changes_nothing(trip: Path) -> None:
    edit = next(command for command in commands.PRODUCT_COMMANDS if command.name == "edit_memory")
    change = {"kind": "replace_string", "old_string": "passport", "new_string": "tickets"}
    (trip / FOLDER / "references" / "linked.md").unlink()  # a write refuses a vault that holds a link out of it
    before = (trip / CHECKLIST).read_bytes()

    def write(page: str) -> None:
        with principal.request_scope(principal.owner_principal(surface="library")):
            invoke_command(edit, trip, path=page, why="test", operation=change)

    with pytest.raises(Exception, match="NOT_FOUND"):
        write(REFERENCE)
    assert (trip / CHECKLIST).read_bytes() == before

    write(CHECKLIST)  # the same edit by the vault path is a good one
    assert b"- tickets" in (trip / CHECKLIST).read_bytes()


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_the_read_page_tool_opens_a_reference_by_its_address(trip: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    mcp = server.build_server(require_auth=False)

    async def read() -> dict[str, Any]:
        async with Client(mcp) as client:
            result = await client.call_tool(*public_call("read_page", {"page": REFERENCE}), raise_on_error=False)
            return result.structured_content

    assert "passport" in asyncio.run(read())["body"]
