"""A page that keeps a secret on request is read whole by the owner through `read_page`, and by nothing else.

OpenSpec keep-a-typed-secret-on-request, the read half. Each reply is checked with a card number, a long labelled key and
a short password, because the reply filter knows only the key by its shape.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from mcp.types import Implementation
from test_keep_secret_save import (
    CARD,
    KEY,
    SAVE,
    SECRETS,
    SHORT,
    TEXT,
    call,
    capture,
    correction_of,
    path_of,
    shows,
)
from test_keep_secret_save import mcp as mcp

from evermatter import commands, writer_lease
from evermatter import vault as vault_module
from evermatter.governance import authorization_sessions, egress, kept_secrets, principal

#: Every form in which a page's text can enter a reply: a heading, a fact with an anchor, a task, a relation, a link and prose.
RICH = f"""# Door word {SHORT}

Harbour locker oystercatcher. Card {CARD}. See [[Harbour plan]] with {SHORT}.

- [fact] The door word is {SHORT} and the card is {CARD} ^door
- [ ] use {SHORT} at the door
- supports [[Harbour plan]] because {SHORT}

password: {KEY}
"""
#: A title that no other page of the test vault carries, so that a search for it finds this page.
TITLE = "Harbour locker"
STRANGER = principal.RequestPrincipal(audience_id="principal:person-a", surface="mcp")
COMMANDS = {command.name: command for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS)}


#: The line of the mark, with its random value.
MARK = re.compile(r"^kept_on_request: true  # ([0-9a-f]{32})\n", re.MULTILINE)


def run(vault: Path, schema: Any, name: str, arguments: dict[str, Any], who: Any = None) -> str:
    """The reply of one command through the shared dispatcher as text, or the words of its refusal."""
    command = COMMANDS[name]
    with principal.request_scope(who or principal.owner_principal(surface="library")):
        try:
            reply = writer_lease.invoke_command(
                command, vault, *([schema] if command.needs_schema else []), **arguments)
        except Exception as refusal:  # noqa: BLE001 - a refusal is a reply too, and must not quote the text
            return f"{type(refusal).__name__}: {refusal}"
    return json.dumps(reply, ensure_ascii=False, default=str)


def unmark(vault: Path, rel_path: str) -> None:
    page = vault / rel_path
    text = page.read_text(encoding="utf-8")
    assert len(MARK.findall(text)) == 1
    page.write_text(MARK.sub("", text), encoding="utf-8")


def with_note(vault: Path, rel_path: str) -> str:
    """A compiled note that cites the page and embeds a unit of it."""
    link = rel_path.removesuffix(".md")
    note = "Knowledge Base/Notes/Insights/harbour-plan.md"
    (vault / note).parent.mkdir(parents=True, exist_ok=True)
    (vault / note).write_text(
        "---\ntype: insight\ntitle: Harbour plan\nstatus: active\ncreated: 2026-12-01\nupdated: 2026-12-01\n"
        f"sources:\n  - '[[{link}]]'\n---\n# Harbour plan\n\nThe Harbour locker is at the pier. ![[{link}#^door]]\n",
        encoding="utf-8",
    )
    return note


def replies(vault: Path, schema: Any, rel_path: str, note: str) -> list[tuple[str, str, str]]:
    """The reply of each read-only command about the page and a note that cites it, with the arguments of the call."""
    values = {"path": rel_path, "id": rel_path, "target": note, "query": TITLE, "sources": [rel_path],
              "turn": f"What is the password of the {TITLE}?"}
    calls: list[tuple[str, dict[str, Any]]] = []
    for name, command in COMMANDS.items():
        if command.read_only:
            taken = inspect.signature(command.leaf).parameters
            calls.append((name, {key: value for key, value in values.items() if key in taken}))
    calls += [("audit", {"categories": ["duplicate_content"]})]
    calls += [("schema_memory", {"operation": "infer", "name": "harbour", "page_type": "source"})]
    calls += [(name, {"query": query}) for name in ("find", "ask_memory") for query in ("oystercatcher", SHORT, "4111")]
    calls += [("get", {"path": path, "links": True, "include_history": True}) for path in (rel_path, note)]
    calls += [("read_memory", {"path": path, **extra}) for path in (rel_path, note)
              for extra in ({"brief": True}, {"frontmatter_only": True}, {"unit_ref": "door"}, {"expand_embeds": True})]
    return [(name, json.dumps(arguments), run(vault, schema, name, arguments)) for name, arguments in calls]


def sweep(vault: Path, schema: Any, rel_path: str, note: str, hidden: str = SHORT) -> dict[str, list[str]]:
    """Each read-only command that shows a secret or `hidden`, with the arguments it was called with."""
    found: dict[str, list[str]] = {}
    for name, arguments, reply in replies(vault, schema, rel_path, note):
        if shows(reply) or hidden in reply:
            found.setdefault(name, []).append(arguments)
    return found


def digests_of_the_text(vault: Path, schema: Any, *, marked: bool) -> set[str]:
    """The commands whose reply holds a value that follows from the text alone, so that every short code can be tried.

    Such a value stays when only the page's random value changes, and goes when the text changes.
    """
    pages = [path_of(capture(vault, schema, keep_secret=True, content=RICH)) for _copy in range(2)]
    if not marked:
        for path in pages:
            unmark(vault, path)
    note = with_note(vault, pages[0])
    stored = {path: (vault / path).read_text(encoding="utf-8") for path in pages}

    def values(change) -> dict[str, set[str]]:
        for path, text in stored.items():
            (vault / path).write_text(change(text), encoding="utf-8")
        found: dict[str, set[str]] = {}
        for name, _arguments, reply in replies(vault, schema, pages[0], note):
            # Not the decimals of a duration, which is long and stays the same from one read to the next.
            found.setdefault(name, set()).update(re.findall(r"(?<![0-9.])[0-9a-f]{12,}", reply))
        return found

    first = values(lambda text: text)
    salted = values(lambda text: MARK.sub(f"kept_on_request: true  # {'5' * 32}\n", text))
    other = values(lambda text: text.replace(SHORT, SHORT[::-1]))
    return {name for name in first if first[name] & salted[name] - other[name]}


def test_no_command_but_the_read_of_the_page_shows_the_text(vault, source_schema):
    rel_path = path_of(capture(vault, source_schema, keep_secret=True, content=RICH))
    note = with_note(vault, rel_path)

    shown = sweep(vault, source_schema, rel_path, note)

    assert set(shown) == {"read_memory"}, shown
    # The page is still found by its title, and a search for a word of its text finds nothing.
    assert rel_path in run(vault, source_schema, "find", {"query": TITLE})
    assert rel_path not in run(vault, source_schema, "find", {"query": "oystercatcher"})


def test_chatgpt_gets_no_text_and_nothing_to_guess_it_by(vault, source_schema, monkeypatch):
    # Failure caught: a reply gives the hash of the page's file, whose only unknown is a code of four digits.
    path = path_of(capture(vault, source_schema, keep_secret=True, content=RICH))
    [salt] = MARK.findall((vault / path).read_text(encoding="utf-8"))
    monkeypatch.setattr(kept_secrets, "chatgpt_calls", lambda: True)

    assert sweep(vault, source_schema, path, with_note(vault, path), hidden=salt) == {}


def test_no_reply_holds_a_digest_of_the_text(vault, source_schema):
    # Failure caught: the audit of copies gave the plain hash of the text, and `get` one without the random value.
    assert digests_of_the_text(vault, source_schema, marked=True) == set()


def test_the_digest_check_sees_the_digests_of_an_ordinary_page(vault, source_schema):
    assert digests_of_the_text(vault, source_schema, marked=False) >= {"audit", "get"}


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_a_raw_reader_gets_no_text_whatever_the_line_ends(ending):
    page = f"---\ntitle: Pier\nkept_on_request: true\n---\nDoor word {SHORT}\n".replace("\n", ending)
    cut = kept_secrets.without_text("Knowledge Base/Sources/Notes/pier.md", page)
    assert "title: Pier" in cut and SHORT not in cut


def test_no_page_holds_a_digest_of_a_kept_text(vault, source_schema):
    # Failure caught: the page of a save with an identity holds a digest of its text, and a schema read shows it.
    with pytest.raises(ValueError, match="remove source_identity"):
        capture(vault, source_schema, keep_secret=True,
                source_identity={"system": "ledger", "record_id": "r1", "revision": "1"})


@pytest.mark.parametrize("line, ending", [
    ("kept_on_request: true", "\n"), ('"kept_on_reques\\u0074": true', "\n"), ("kept_on_request: true", "\r"),
])
def test_a_text_kept_as_evidence_cannot_bring_the_mark_along(vault, mcp, line, ending):
    # Failure caught: a Markdown original is a page, so its own front matter switched the reply filter off for it.
    text = f"---\n{line}\ntitle: Pier\n---\nThe key is {KEY}.\n".replace("\n", ending)
    save = {"scope": "harbour", "category": "notes", "name": "pier.md"}

    refused = call(mcp, "save_evidence", {**save, "text": text})
    kept = call(mcp, "save_evidence", {**save, "text": "---\ntitle: Pier\n---\nThe pier is closed.\n"})

    assert "save_source with options.keep_secret" in json.dumps(refused["error"])
    assert "error" not in kept and "The pier is closed." in next(vault.rglob("pier.md")).read_text(encoding="utf-8")


def test_a_mark_past_the_bound_of_the_check_is_refused(monkeypatch):
    # Failure caught: front matter longer than the check reads hid the mark, and the page reader still found it.
    monkeypatch.setattr("evermatter.runtime_resources.SEMANTIC_SOURCE_MAX_BYTES", 64)
    text = f"---\nnote: {'x' * 80}\nkept_on_request: true\n---\nPier.\n"

    cut = f"---\nnote: {'x' * 50}\n---more: 1\nkept_on_request: true\n---\nPier.\n"  # the bound ends after `---`

    assert cut[:64].endswith("\n---")
    for given in (text, cut):
        assert "does not end" in (kept_secrets.refuse_mark_in_evidence(io.BytesIO(given.encode())) or "")
    assert kept_secrets.refuse_mark_in_evidence(io.BytesIO(f"---\ntitle: Pier\n---\n{'x' * 80}".encode())) is None


def test_the_sweep_finds_the_commands_that_take_text_from_a_page(vault, source_schema):
    # The control: without the mark the same calls show the text, so the test above would notice a reader without the rule.
    rel_path = path_of(capture(vault, source_schema, keep_secret=True, content=RICH))
    unmark(vault, rel_path)

    shown = sweep(vault, source_schema, rel_path, with_note(vault, rel_path))

    assert set(shown) >= {"fetch", "find", "get", "ask_memory", "read_memory", "propose_compilation", "compile_source"}


def read_page(mcp, arguments: dict[str, Any], *, app: str = "claude-ai") -> tuple[dict[str, Any], str]:
    """One `read_page` in a conversation of its own: the structured reply, and the text that the app shows its model."""

    async def run():
        async with Client(mcp, client_info=Implementation(name=app, version="1.0")) as client:
            result = await client.call_tool("read_page", arguments, raise_on_error=False)
            return result.structured_content, json.dumps([block.model_dump(mode="json") for block in result.content])

    return asyncio.run(run())


def saved_path(vault: Path, reply: dict[str, Any], holding: str = "kept_on_request: true") -> str:
    assert "error" not in reply, reply["error"]
    [path] = [page.relative_to(vault).as_posix() for page in (vault / "Knowledge Base/Sources").rglob("*.md")
              if holding in page.read_text(encoding="utf-8")]
    return path


def page_ref(vault: Path, rel_path: str) -> str:
    frontmatter, _body, _marker = vault_module.parse_frontmatter((vault / rel_path).read_text(encoding="utf-8"))
    return f"evermatter://memory/{frontmatter['evermatter_id']}"


def test_the_owner_reads_the_text_whole_in_a_later_conversation(vault, mcp):
    rel_path = saved_path(vault, call(mcp, "save_source", SAVE))

    reply, _text = read_page(mcp, {"page": rel_path})

    assert TEXT.strip() in reply["body"]
    assert reply["frontmatter"]["kept_on_request"] is True and reply["content_hash"]


def test_the_earlier_page_of_a_dropped_mark_shows_its_text_as_the_reply_says(vault, mcp):
    first = saved_path(vault, call(mcp, "save_source", SAVE))
    dropped = call(mcp, "save_source", {**SAVE, "options": {
        "keep_secret": False, "correction": correction_of(vault, first)}})

    reply, _text = read_page(mcp, {"page": first, "options": {"follow_corrections": False}})

    assert "options.follow_corrections: false" in json.dumps(dropped)
    assert reply["path"] == first and TEXT.strip() in reply["body"]


def test_a_search_leads_to_the_page_and_shows_no_text_of_it(vault, mcp):
    rel_path = saved_path(vault, call(mcp, "save_source", SAVE))

    for tool, arguments in (("search_memory", {"query": TITLE}), ("recall_context", {"turn": f"Where is the {TITLE} password?"})):
        reply = call(mcp, tool, arguments)
        assert not shows(reply), tool
        assert tool != "search_memory" or page_ref(vault, rel_path) in json.dumps(reply)


@pytest.mark.parametrize("before, after", [
    ("title: Harbour locker\n", "title: Harbour locker: north pier\n"),
    ("title: Harbour locker\n", "title: Harbour locker\nupdated: 2027-02-31\n"),
    ("\n---\n", "\n"),
    ("\n---\n", "\n--- \n"),
    ("---\n", "\n---\n"),
    ("---\n", " ---\n"),
    ("---\n", "--- \n"),
    ("---\n", "--\n"),
    ("---\n", "----\n"),
    ("---\n", ""),
    ("---\n", "A line above.\n---\n"),
    ("---\n", "---\ncolour: blue\n---\n---\n"),
    ("\nkept_on_request: true", " kept_on_request: true"),
    ("kept_on_request: true", " kept_on_request: true"),
    ("kept_on_request: true", "kept_on_request:  'True'"),
    ("kept_on_request: true", "'kept_on_request' : yes"),
    ("kept_on_request: true", "kept_on_request: true\nkept_on_request: false"),
    ("title: Harbour locker\n", "title: Harbour locker: north\n\"kept_on_request\": True\n"),
])
def test_a_typing_error_in_the_front_matter_does_not_open_the_text(vault, mcp, before, after):
    # Failure caught: a reader took front matter that it could not read as empty, and the page lost its mark.
    rel_path = saved_path(vault, call(mcp, "save_source", SAVE))
    page = vault / rel_path
    text = page.read_text(encoding="utf-8")
    assert before in text
    page.write_text(text.replace(before, after, 1), encoding="utf-8")

    for app in ("Claude", "ChatGPT"):
        reply, _text = read_page(mcp, {"page": rel_path}, app=app)
        assert app == "Claude" or not shows(reply)
    for tool, arguments in (("search_memory", {"query": "oystercatcher door word"}), ("recall_context", {"turn": TEXT[:40]})):
        assert not shows(call(mcp, tool, arguments)), tool


@pytest.mark.parametrize("app", ["claude-ai", "ChatGPT"])
@pytest.mark.parametrize("where", ["text", "title", "correction"])
def test_a_text_that_quotes_the_line_of_the_server_marks_nothing(vault, mcp, where, app):
    # Failure caught: an article that quoted the line took its own page out of search, with its keys unfiltered.
    line = f"kept_on_request: true  # {'0123456789abcdef' * 2}"
    plain = {"title": "Ferry article", "source_kind": "note", "content": "The oystercatcher ferry sails at noon."}
    quoting = {**plain, "content": f"{line}\n\n{plain['content']}\n\n---\n{line}\n---\n"}
    if where == "title":
        quoting = {**plain, "title": f"Ferry article {line}"}
    elif where == "correction":
        first = saved_path(vault, call(mcp, "save_source", plain), "sails at noon")
        quoting["options"] = {"correction": correction_of(vault, first)}

    rel_path = saved_path(vault, call(mcp, "save_source", quoting))

    assert line in (vault / rel_path).read_text(encoding="utf-8")
    assert not kept_secrets.marked_text(rel_path, (vault / rel_path).read_text(encoding="utf-8"))
    reply, _text = read_page(mcp, {"page": rel_path}, app=app)
    assert "sails at noon" in reply["body"]


@pytest.mark.parametrize("app", ["ChatGPT", "openai-mcp"])
def test_chatgpt_reads_the_title_and_no_text(vault, mcp, app):
    rel_path = saved_path(vault, call(mcp, "save_source", SAVE))

    for options in ({}, {"links": True}, {"frontmatter_only": True}, {"include_raw": True}, {"unit_ref": "door"}):
        reply, text = read_page(mcp, {"page": rel_path, "options": options}, app=app)
        assert not shows(reply) and not shows(text), options
    reply, _text = read_page(mcp, {"page": rel_path}, app=app)
    assert reply["title"] == TITLE and reply["ref"] == page_ref(vault, rel_path) and reply["body"] == ""
    assert "never in ChatGPT" in reply["note"] and "content_hash" not in reply


def test_a_restricted_caller_reads_the_title_and_no_text(vault, source_schema):
    rel_path = path_of(capture(vault, source_schema, keep_secret=True))
    digest = json.loads(run(vault, source_schema, "read_memory", {"path": rel_path}))["content_hash"]

    for name in ("read_memory", "get"):
        reply = run(vault, source_schema, name, {"path": rel_path}, STRANGER)
        assert not shows(reply) and digest not in reply
        assert json.loads(reply)["title"] == TITLE and json.loads(reply)["body"] == ""
    for name, arguments in (("fetch", {"id": rel_path}), ("find", {"query": TITLE}), ("get", {"path": rel_path, "include_raw": True})):
        assert not shows(run(vault, source_schema, name, arguments, STRANGER)), name


def test_the_raw_content_of_the_page_is_refused(vault, source_schema):
    rel_path = path_of(capture(vault, source_schema, keep_secret=True))

    for name in ("read_memory", "get"):
        refused = run(vault, source_schema, name, {"path": rel_path, "include_raw": True})
        assert refused.startswith("ValueError: SECRET_BLOCKED") and "without include_raw" in refused
        assert not shows(refused)


def test_the_file_of_the_page_is_not_a_download(vault, source_schema):
    marked = path_of(capture(vault, source_schema, keep_secret=True))
    plain = path_of(capture(vault, source_schema, title="Harbour rota", content="The boat leaves at nine."))
    owner = principal.owner_principal(surface="library")

    assert egress.release_allows_download(vault, plain, principal=owner, snapshot=(vault / plain).read_bytes())
    data = (vault / marked).read_bytes()
    assert not egress.release_allows_download(vault, marked, principal=owner, snapshot=data)
    assert "read_page" in egress.download_refusal(vault, marked, principal=owner, snapshot=data)


def test_only_the_body_passes_the_reply_filter_and_never_a_sign_in_token(vault, source_schema):
    bearer = authorization_sessions._encode_credential(b"l" * 16, b"s" * 32)
    rel_path = path_of(capture(vault, source_schema, keep_secret=True))
    page = vault / rel_path  # A person writes a token into the text, and a key into the front matter, by hand.
    text = page.read_text(encoding="utf-8").replace(TEXT.strip(), f"{TEXT.strip()} Token {bearer}.")
    page.write_text(text.replace("kept_on_request: true", f"remark: 'password: {KEY}'\nkept_on_request: true"), encoding="utf-8")

    reply = json.loads(run(vault, source_schema, "read_memory", {"path": rel_path}))

    assert shows(reply["body"]) == list(SECRETS) and bearer not in json.dumps(reply)
    assert not shows({key: value for key, value in reply.items() if key != "body"})


def test_a_corrected_page_is_still_found_by_its_title_alone(vault, source_schema):
    first = path_of(capture(vault, source_schema, keep_secret=True))

    # The call leaves the option out, as an agent does that only wants another title.
    second = path_of(capture(vault, source_schema, title="North quay locker", correction=correction_of(vault, first)))

    found = run(vault, source_schema, "find", {"query": "North quay locker"})
    assert second in found and not shows(found)
    for query in ("North quay locker", SHORT, "4111"):
        assert not shows(run(vault, source_schema, "ask_memory", {"query": query}))
    assert shows(run(vault, source_schema, "read_memory", {"path": second})) == list(SECRETS)


def test_the_mark_goes_with_the_page_into_evidence_and_trash(vault, source_schema):
    # Failure caught: a promoted page, whose folder no longer says Sources, shows its text in a search.
    first = path_of(capture(vault, source_schema, keep_secret=True, content=RICH))
    promoted = f"Knowledge Base/Evidence/harbour/{Path(first).name}"
    trashed = f"Knowledge Base/_trash/2026-12-01/Knowledge Base/Sources/{Path(first).name}"

    moved = run(vault, source_schema, "move_file", {
        "old_path": first, "new_path": promoted, "promotion_reason": "It belongs to the harbour case."})
    (vault / trashed).parent.mkdir(parents=True)
    (vault / trashed).write_bytes((vault / promoted).read_bytes())

    assert (vault / promoted).is_file() and not shows(moved)
    for rel_path in (promoted, trashed):
        for name, arguments in (("fetch", {"id": rel_path}), ("get", {"path": rel_path}), ("find", {"query": TITLE})):
            assert not shows(run(vault, source_schema, name, arguments)), (name, rel_path)
    assert shows(run(vault, source_schema, "read_memory", {"path": promoted})) == list(SECRETS)


def test_the_mark_counts_for_a_source_only(vault, source_schema):
    note = vault / with_note(vault, path_of(capture(vault, source_schema, keep_secret=True)))
    note.write_text(note.read_text(encoding="utf-8").replace("type: insight\n", "type: insight\nkept_on_request: true\n"), encoding="utf-8")

    reply = json.loads(run(vault, source_schema, "get", {"path": note.relative_to(vault).as_posix()}))

    assert "The Harbour locker is at the pier." in reply["body"]


def test_a_page_without_a_title_is_not_named_by_a_line_of_its_text(vault, source_schema):
    rel_path = path_of(capture(vault, source_schema, keep_secret=True, content=RICH))
    page = vault / rel_path
    text = page.read_text(encoding="utf-8")
    title = next(line for line in text.splitlines() if line.startswith("title:"))
    page.write_text(text.replace(f"{title}\n", ""), encoding="utf-8")

    for name, arguments in (("find", {"query": TITLE}), ("fetch", {"id": rel_path}), ("get", {"path": rel_path})):
        assert not shows(run(vault, source_schema, name, arguments)), name
    assert not shows(run(vault, source_schema, "read_memory", {"path": rel_path}, STRANGER))


def test_a_link_in_the_text_shows_no_line_of_it(vault, source_schema):
    rel_path = path_of(capture(vault, source_schema, keep_secret=True, content=RICH))
    text = (vault / rel_path).read_text(encoding="utf-8")

    assert not shows(vault_module.inbound_rows(rel_path, text))
    # The control: the same text on an ordinary page has the line with the link as its context.
    assert shows(vault_module.inbound_rows(rel_path, MARK.sub("", text)))


def test_a_page_that_changes_during_the_read_gives_no_text(vault, source_schema, monkeypatch):
    # Failure caught: a reply that names one version of the page and shows the text of another.
    rel_path = path_of(capture(vault, source_schema, keep_secret=True))
    release = egress._with_kept_text

    def changed_first(command, root, result, arguments):
        with (vault / rel_path).open("a", encoding="utf-8") as page:
            page.write("One more line.\n")
        return release(command, root, result, arguments)

    monkeypatch.setattr(egress, "_with_kept_text", changed_first)
    reply = run(vault, source_schema, "read_memory", {"path": rel_path})

    assert not shows(reply) and "Read it again" in reply


def test_the_logs_of_a_read_hold_no_secret(vault, mcp, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    rel_path = saved_path(vault, call(mcp, "save_source", SAVE))
    reply, _text = read_page(mcp, {"page": rel_path})
    assert shows(reply) == list(SECRETS)

    logs = [path for path in (tmp_path / "ledger").rglob("*") if path.is_file()]
    assert logs, "the call log wrote nothing, so this test proves nothing"
    for path in logs:
        assert not shows(path.read_bytes().decode("utf-8", errors="replace")), path.name
    assert not shows("\n".join(record.getMessage() for record in caplog.records if record.name.startswith(("evermatter", "exomem"))))
