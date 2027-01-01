"""No operation shows or copies a kept text, whichever one an agent sends the page to.

OpenSpec keep-a-typed-secret-on-request. `test_keep_secret_read` reads the page with every read-only command. Here each
operation of the two general tools gets the page in every argument that can name one, and the vault is searched for a copy.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from mcp.types import Implementation
from test_collection_store_service import CID
from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_keep_secret_read import RICH, saved_path, with_note
from test_keep_secret_save import CARD, SAVE, SHORT, call, correction_of
from test_keep_secret_save import mcp as mcp

from evermatter import client_artifacts, commands
from evermatter.cli_ops import OpError
from evermatter.governance import kept_secrets
from evermatter.public_surface import DOORS, help_for, public_surface

ONE = ("path", "old_path", "page", "ref", "source", "target", "unit_ref", "candidate", "record_path", "id")
MANY = ("paths", "pages", "refs", "sources", "selected_paths", "only_paths", "selector_paths")
#: A kept list that an import can read: a table, and a data file as adoption keeps one.
TABLE = f"| place | code |\n| --- | --- |\n| locker | {SHORT} |\n| shed | {CARD} |\n"
FENCED = f"```csv\nplace,code\nlocker,{SHORT}\nshed,{CARD}\n```\n"


def calls(rel_path: str) -> list[tuple[str, str, dict[str, Any]]]:
    """A call of each operation of the general tools that can name a page, with the page in every such argument."""
    offered = commands.product_commands_for("mcp")
    made = []
    for door in DOORS.values():
        for operation in public_surface().door_operations(door, offered):
            try:
                told = help_for(operation.name, offered)
            except OpError:
                continue  # an operation that this server does not offer
            # The help of an operation that both tools carry has a part for each of them.
            told = next((part for part in told.get("tools", ()) if part["tool"] == door), told)
            taken = told.get("arguments") or {}
            # One name and a list of names exclude each other in one call, so each gets a call of its own.
            for named in ({name: rel_path for name in ONE if name in taken},
                          {name: [rel_path] for name in MANY if name in taken}):
                if not named:
                    continue
                example = {**((told.get("example") or {}).get("arguments") or {})}
                for other in {*ONE, *MANY} - set(named):
                    example.pop(other, None)
                if "new_path" in example:
                    example["new_path"] = rel_path.replace(".md", "-moved.md")
                made.append((door, operation.name, {**example, **named}))
    return made


def copies(vault: Path) -> set[str]:
    """The files that hold the text and not the mark."""
    found = set()
    for path in vault.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".csv", ".json", ".jsonl", ".txt", ".yaml"}:
            text = path.read_text(encoding="utf-8", errors="replace")
            if SHORT in text and f"{kept_secrets.FIELD}: true" not in text:
                found.add(path.relative_to(vault).as_posix())
    return found


@pytest.mark.timeout(300)
@pytest.mark.parametrize("side, part", [("read", slice(None)), ("write", slice(0, None, 2)), ("write", slice(1, None, 2))])
def test_no_operation_that_can_name_the_page_shows_or_copies_its_text(vault, mcp, side, part):
    rel_path = saved_path(vault, call(mcp, "save_source", {**SAVE, "content": RICH}))
    note = with_note(vault, rel_path)
    stored = {path: (vault / path).read_bytes() for path in (rel_path, note)}
    made = [(door, name, arguments) for door, name, arguments in calls(rel_path) if door == DOORS[side]]
    assert ({"files.move", "sources.compile"} if side == "read" else {"files.move", "media.process"}) <= {
        name for _door, name, _arguments in made}
    made = made[part]  # the writes in two halves, because a test has a limited time
    shown, copied = [], {}

    async def sweep() -> None:
        async with Client(mcp, client_info=Implementation(name="claude-ai", version="1")) as client:
            for door, name, arguments in made:
                result = await client.call_tool(
                    door, {"operation": name, "arguments": arguments}, raise_on_error=False)
                if SHORT in json.dumps([block.model_dump(mode="json") for block in result.content], ensure_ascii=False):
                    shown.append(name)
                if side == "read":
                    continue
                if new := copies(vault):
                    copied[name] = new
                for path in new:
                    (vault / path).unlink()
                for path, data in stored.items():
                    if not (vault / path).is_file() or (vault / path).read_bytes() != data:
                        (vault / path).parent.mkdir(parents=True, exist_ok=True)
                        (vault / path).write_bytes(data)

    asyncio.run(sweep())

    assert (shown, copied) == ([], {})


def written(root: Path, content: str, *, marked: bool) -> str:
    """The page that a save of `content` writes, in a vault that has no schema documents for a save."""
    path = f"Knowledge Base/Sources/Note/2026-12-01-harbour-locker-{len(content)}.md"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(
        "---\ntype: source\ntitle: Harbour locker\nsource_type: note\ncaptured: 2026-12-01T10:00:00Z\n"
        f"{kept_secrets.mark_line() + chr(10) if marked else ''}tags: []\ningested_into: []\n---\n\n"
        f"# Harbour locker\n\n## Capture\n\n{content}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("chatgpt", [False, True])
@pytest.mark.parametrize("mode", ["preview", "start"])
def test_an_import_does_not_take_the_page_as_its_file(service, monkeypatch, mode, chatgpt):
    # Failure caught: a preview showed the cells of a kept table, also to ChatGPT.
    pages = {content: written(service.root, content, marked=True) for content in (TABLE, FENCED)}
    monkeypatch.setattr(kept_secrets, "chatgpt_calls", lambda: chatgpt)

    # Without a format, only a preview gets as far as the page.
    unnamed = [(FENCED, {})] if mode == "preview" else []
    for content, sent in [(TABLE, {"format": "markdown-table"}), (FENCED, {"format": "csv"}), *unnamed]:
        # A start and a Markdown table name the collection that takes the rows. A preview of a file drafts one.
        drafted = mode == "preview" and content == FENCED
        into = {} if drafted else {"collection": CID}
        mapping = {} if drafted else {"mapping": {"fields": {"title": "place"}}}
        with pytest.raises(OpError) as refused:
            served_call(service.root, "record_memory", action="import", **into,
                        import_request={"mode": mode, "source_ref": pages[content], **sent, **mapping})
        assert kept_secrets.NOT_IMPORTED in str(refused.value.message), refused.value
        assert SHORT not in str(refused.value.message) + json.dumps(refused.value.details, default=str)


@pytest.mark.parametrize("spoil", [
    pytest.param(lambda raw: raw.replace(b"tags: []", b"tags: [" + b"locker, " * 9000 + b"shed]"), id="very long"),
    pytest.param(lambda raw: raw.replace(b"\n", b"\r"), id="line ends"),
    pytest.param(lambda raw: raw.replace(b"Harbour locker", b"Harbour l\xf6cker", 1), id="encoding"),
    pytest.param(lambda raw: raw.replace(b"tags: []", b"tags: ["), id="damaged"),
])
def test_an_import_refuses_the_page_when_its_front_matter_is_unusual(service, spoil):
    # Failure caught: a header that the check could not read counted as an ordinary file, and its cells were shown.
    path = written(service.root, TABLE, marked=True)
    (service.root / path).write_bytes(spoil((service.root / path).read_bytes()))

    with pytest.raises(OpError) as refused:
        served_call(service.root, "record_memory", action="import", collection=CID,
                    import_request={"mode": "preview", "source_ref": path, "format": "markdown-table",
                                    "mapping": {"fields": {"title": "place"}}})

    assert kept_secrets.NOT_IMPORTED in str(refused.value.message), refused.value


def test_the_same_text_on_an_ordinary_page_is_previewed(service):
    # The control: only the mark keeps the import out.
    ordinary = written(service.root, TABLE, marked=False)

    reply = served_call(service.root, "record_memory", action="import", collection=CID,
                        import_request={"mode": "preview", "source_ref": ordinary, "format": "markdown-table",
                                        "mapping": {"fields": {"title": "code"}}})

    assert reply["would_insert"] == 2


def test_a_file_cannot_correct_the_page(vault, mcp):
    # Failure caught: the file lay beside the marked page, open to every app, and the reply said that no search shows it.
    first = saved_path(vault, call(mcp, "save_source", SAVE))
    file = {"file_id": "file-1", "file_name": "locker.txt", "download_url": "https://files.invalid/1"}

    refused = call(mcp, "save_source", {"title": "Harbour locker", "source_kind": "note", "files": [file],
                                        "options": {"correction": correction_of(vault, first)}})

    assert "a file cannot keep one" in json.dumps(refused)


def test_a_file_in_place_of_the_text_is_not_said_to_be_cut(vault, mcp, monkeypatch, tmp_path):
    # Failure caught: the reply said that card numbers are cut, and the stored file and its page showed the whole number.
    first = saved_path(vault, call(mcp, "save_source", SAVE))
    kept = tmp_path / "locker.txt"
    kept.write_text(TABLE, encoding="utf-8")
    monkeypatch.setattr(client_artifacts, "stage_artifact", lambda *_args, **_kwargs: client_artifacts.StagedArtifact(
        file_id="file-1", path=kept, filename="locker.txt", content_type="text/plain", size=kept.stat().st_size,
        sha256=hashlib.sha256(kept.read_bytes()).hexdigest()))

    reply = call(mcp, "save_source", {
        "title": "Harbour locker", "source_kind": "note",
        "files": [{"file_id": "file-1", "file_name": "locker.txt", "download_url": "https://files.invalid/1"}],
        "options": {"keep_secret": False, "correction": correction_of(vault, first)}})

    assert "stored as it came, with any password, code or card number in it" in json.dumps(reply)
    assert "are cut" not in json.dumps(reply)
    assert any(CARD in path.read_text(encoding="utf-8") for path in vault.rglob("*locker*.txt"))
