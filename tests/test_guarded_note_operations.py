"""A service caller reads a note, then creates, supersedes or retires notes bound to the version it read.

Every test calls the `notes.*` door operations through a served MCP door, as a service integrator does.
"""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from fastmcp import Client
from held_boundary import held_boundary
from test_compiled_history import _correct
from test_connector_boundary import PUBLIC, configured_boundary  # noqa: F401
from test_observe_memory import PAGE as HISTORY_PAGE
from test_observe_memory import _page_source, _write_page
from test_rest_api import _client

from evermatter import (
    capabilities,
    cell_identity,
    command_surface,
    commands,
    graph_sync,
    guarded_notes,
    semantic_contract,
    server,
    state_migration,
    write_intake,
    writer_lease,
)
from evermatter.__main__ import main
from evermatter.governance import principal

pytestmark = pytest.mark.timeout(600)

#: A fixture insight whose links to two other notes qualify it as related.
LINKED = "Knowledge Base/Notes/Insights/rrf-fusion-beats-score-normalization.md"
TEXT = "## Observations\n\n- [finding] The harbour tide table shifts by an hour in spring.\n"
REVIEW_REASON = "The note stands alone in this vault."
#: The design's closed reply fields of each write commit (D1). A replay of a create or a supersede adds
#: `current_content_hash` when the note changed after the commit.
CREATE_REPLY = {"path", "ref", "content_hash", "already_committed", "warnings"}
SUPERSEDE_REPLY = CREATE_REPLY | {"old_path", "old_ref"}
STATUS_REPLY = {"path", "ref", "content_hash", "status", "warnings"}


def _hash(vault: Path, rel: str) -> str:
    return hashlib.sha256((vault / rel).read_bytes()).hexdigest()


def _edit_on_disk(vault: Path, rel: str, old: str, new: str) -> None:
    """Another writer, such as the owner's editor, changes the stored file."""
    target = vault / rel
    text = target.read_text(encoding="utf-8")
    assert old in text
    target.write_text(text.replace(old, new, 1), encoding="utf-8")


def _code(reply: dict) -> str | None:
    error = reply.get("error")
    return error.get("code") if isinstance(error, dict) else None


def _notes_named(vault: Path, title: str) -> list[Path]:
    return [path for path in (vault / "Knowledge Base").rglob("*.md") if path.stem == title]


def _serve(scenario):
    """Run `scenario(call)` against one served door, as a deployed cell serves its callers."""

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            async def call(operation: str, arguments: dict, *, key: str | None = None) -> dict:
                door = "inspect_memory" if operation == "notes.read" else "manage_memory"
                meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: key} if key is not None else None
                result = await client.call_tool(
                    door, {"operation": operation, "arguments": arguments}, raise_on_error=False, meta=meta,
                )
                payload = result.structured_content or {
                    "error": " ".join(getattr(block, "text", "") for block in result.content)
                }
                reply = payload.get("result", payload)
                # The MCP seam names the serving vault in a `store` block after the leaf's fields (design D7 of
                # name-the-serving-vault); REST and CLI carry none, so the closed reply is the rest.
                return {name: value for name, value in reply.items() if name != "store"}

            return await scenario(call, client)

    try:
        return asyncio.run(run())
    finally:
        writer_lease.reset_managers_for_tests()


async def _create(call, title: str, text: str = TEXT, **fields) -> tuple[dict, dict]:
    """Preview a note, then commit the previewed draft with a reviewed-none decision."""
    preview = await call("notes.create", {"title": title, "text": text, "validate_only": True, **fields})
    assert "draft_token" in preview, preview
    committed = await call("notes.create", {
        "title": title, "text": text, **fields,
        **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
        "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
        "relation_review_reason": REVIEW_REASON,
    })
    return preview, committed


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)


def test_discovery_advertises_the_feature_its_limits_and_no_listing_names_it(vault):
    """A served cell that runs the operations but does not advertise them, or teaches them to agents."""
    names = ("read_guarded_note", "create_guarded_note", "supersede_guarded_note", "set_guarded_note_status")
    served = tuple(command for command in commands.PRODUCT_COMMANDS if command.name in names)
    surface = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=False,
        product_commands=tuple(command.name for command in served), contributing_commands=served,
    )
    contract = cell_identity.service_contract(surface)
    assert guarded_notes.FEATURE in contract["operations"]
    assert contract["limits"]["guarded_note_text_bytes"] == guarded_notes.MAX_TEXT_BYTES
    assert contract["limits"]["guarded_note_history_page"] == 50

    async def scenario(call, client):
        tools = await client.list_tools()
        listed = json.dumps([tool.model_dump(mode="json") for tool in tools])
        guides = [
            (await client.call_tool("read_instructions", {"topic": topic}, raise_on_error=False)).structured_content
            for topic in ("manage_memory", "inspect_memory")
        ]
        supersede = next(tool for tool in tools if tool.name == "supersede_note")
        return listed, json.dumps(guides), supersede.input_schema, await call("notes.read", {"path": LINKED})

    listed, guides, typed_supersede, read = _serve(scenario)
    for operation in ("notes.read", "notes.create", "notes.supersede", "notes.set_status"):
        assert operation not in listed and operation not in guides
    assert not any(name in listed for name in names)
    # The typed supersede keeps its schema: the guard belongs to the service operation alone.
    assert "expected_hash" not in json.dumps(typed_supersede)
    assert read["path"] == LINKED and read["content_hash"] == _hash(vault, LINKED)


def test_each_operation_takes_exactly_its_contract_fields():
    """A request field added, dropped or renamed on one operation, which breaks an integrator's calls."""
    note = {"title", "slug", "note_type", "text", "project", "projects", "sources", "tags", "status", "severity",
            "pattern_type", "domain", "started", "duration", "hypothesis", "n", "concluded", "outcome", "medium",
            "recorded", "published", "host", "editor", "bridge_of", "bridge_scope", "bridge_review",
            "project_category"}
    draft = {"draft_id", "draft_hash", "draft_token"}
    review = {"relation_disposition", "relation_review_hash", "relation_review_reason"}
    contract = {
        "read_guarded_note": {"path", "history_limit", "history_continuation"},
        "create_guarded_note": note | {"summary", "topics", "sensitivity", "validate_only"} | draft | review,
        "supersede_guarded_note": {"path", "expected_hash", "reason", "validate_only"} | note | draft | review,
        "set_guarded_note_status": {"path", "expected_hash", "status", "why"} | review,
    }
    published = {command.name: {param.name for param in command.params}
                 for command in commands.PRODUCT_COMMANDS if command.name in contract}
    assert published == contract


def test_an_unknown_field_refuses_before_any_write(vault):
    """A misspelt field that the service drops silently, so the caller believes it was applied."""

    async def scenario(call, client):
        preview = await call("notes.create", {"title": "Tide tables", "text": TEXT, "validate_only": True})
        return await call("notes.create", {
            "title": "Tide tables", "text": TEXT, "colour": "red",
            **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
        })

    refused = _serve(scenario)
    assert _code(refused) == "INVALID_OPERATION_ARGUMENTS", refused
    assert "colour" in refused["error"]["message"]
    assert _notes_named(vault, "Tide tables") == []


def test_a_read_returns_the_hash_that_guards_a_supersede_and_both_links(vault):
    """A read whose hash or supersession links do not match the stored notes, so the next write misfires."""

    async def scenario(call, client):
        read = await call("notes.read", {"path": LINKED})
        arguments = {"path": LINKED, "expected_hash": read["content_hash"], "note_type": "insight",
                     "title": "Rank fusion revisited", "text": TEXT, "reason": "A later benchmark."}
        preview = await call("notes.supersede", {**arguments, "validate_only": True})
        successor = await call("notes.supersede", {
            **arguments, **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
            "relation_review_reason": REVIEW_REASON,
        })
        return (read, successor, await call("notes.read", {"path": successor["path"]}),
                await call("notes.read", {"path": LINKED}))

    read, successor, new, old = _serve(scenario)
    assert set(new) == {"path", "ref", "frontmatter", "text", "content_hash", "status", "status_class",
                        "supersedes", "superseded_by", "revision_history"}, new
    assert new["revision_history"]["returned"] == 0, new["revision_history"]
    # The terminal filter drops the history of a note with no stable ref, as it does for read_memory.
    assert set(read) == set(new) - {"revision_history"}, read
    assert "Reciprocal rank fusion" in read["text"] and read["status_class"] == "live"
    assert successor["already_committed"] is False and successor["old_path"] == LINKED, successor
    assert successor["content_hash"] == _hash(vault, successor["path"])
    assert new["supersedes"] == [{"path": LINKED, "ref": old["ref"]}]
    assert old["superseded_by"] == [{"path": successor["path"], "ref": successor["ref"]}]
    assert old["status_class"] == "superseded"


def test_a_history_longer_than_one_page_pages_on(vault):
    """A history page that drops or repeats revisions, or ignores the caller's page size."""
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        _write_page(vault, source=_page_source("- [rule] Wording 0. ^stable"))
        for index in range(1, 4):
            _correct(vault, f"Wording {index}.", "A source clarified this interpretation.")
    # The corrections' graph rebuilds must end before a server binds the next service lifetime.
    assert graph_sync.drain_active_rebuilds(timeout=120)

    async def scenario(call, client):
        first = await call("notes.read", {"path": HISTORY_PAGE, "history_limit": 2})
        continuation = first["revision_history"]["continuation"]
        second = await call("notes.read", {"path": HISTORY_PAGE, "history_limit": 2,
                                           "history_continuation": continuation})
        return first["revision_history"], second["revision_history"]

    first, second = _serve(scenario)
    assert first["returned"] == 2 and first["truncated"] is True, first
    assert "Wording 2." in first["revisions"][0]["prior"]["source"]
    assert second["returned"] == 1 and second["truncated"] is False, second
    assert "Wording 0." in second["revisions"][0]["prior"]["source"]


def test_a_status_change_refuses_a_note_that_changed_after_the_read(vault):
    """A guarded write that overwrites another writer's later version, or skips the guard on a no-op."""

    async def scenario(call, client):
        read = await call("notes.read", {"path": LINKED})
        _edit_on_disk(vault, LINKED, "more robust", "much more robust")
        current = _hash(vault, LINKED)
        changed = await call("notes.set_status", {"path": LINKED, "expected_hash": read["content_hash"],
                                                  "status": "draft", "why": "Park it."})
        same_status = await call("notes.set_status", {"path": LINKED, "expected_hash": read["content_hash"],
                                                      "status": "active", "why": "Keep it."})
        unchanged = await call("notes.set_status", {"path": LINKED, "expected_hash": current,
                                                    "status": "active", "why": "Keep it."})
        return changed, same_status, unchanged, current

    changed, same_status, unchanged, current = _serve(scenario)
    assert _code(changed) == "STALE_EDIT", changed
    assert _code(same_status) == "STALE_EDIT", same_status
    assert "much more robust" in (vault / LINKED).read_text(encoding="utf-8")
    assert "status: active" in (vault / LINKED).read_text(encoding="utf-8")
    assert unchanged["content_hash"] == current == _hash(vault, LINKED), unchanged


def test_a_supersede_of_a_changed_predecessor_refuses_in_preview_and_commit(vault):
    """A supersede that retires a version its caller never saw."""

    async def scenario(call, client):
        read = await call("notes.read", {"path": LINKED})
        arguments = {"path": LINKED, "expected_hash": read["content_hash"], "note_type": "insight",
                     "title": "Rank fusion revisited", "text": TEXT}
        preview = await call("notes.supersede", {**arguments, "validate_only": True})
        _edit_on_disk(vault, LINKED, "more robust", "much more robust")
        stale_preview = await call("notes.supersede", {**arguments, "validate_only": True})
        stale_commit = await call("notes.supersede", {
            **arguments, **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
            "relation_review_reason": REVIEW_REASON,
        })
        return stale_preview, stale_commit

    stale_preview, stale_commit = _serve(scenario)
    assert _code(stale_preview) == "STALE_EDIT", stale_preview
    assert _code(stale_commit) == "STALE_EDIT", stale_commit
    assert _notes_named(vault, "Rank fusion revisited") == []
    assert "status: active" in (vault / LINKED).read_text(encoding="utf-8")


def test_a_create_commits_only_its_draft_and_its_hash_guards_the_next_write(vault):
    """A commit without a preview, a create that needs a relation review, or a reply hash that the next write cannot use."""

    async def scenario(call, client):
        without_draft = await call("notes.create", {"title": "Tide tables", "text": TEXT})
        preview = await call("notes.create", {"title": "Tide tables", "text": TEXT, "validate_only": True}, key="k-1")
        draft = {name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")}
        # The preview shared the commit's key, and the commit still runs.
        committed = await call("notes.create", {"title": "Tide tables", "text": TEXT, **draft}, key="k-1")
        parked = await call("notes.set_status", {"path": committed["path"], "expected_hash": committed["content_hash"],
                                                 "status": "draft", "why": "Park it until the survey."})
        return without_draft, preview, committed, parked

    without_draft, preview, committed, parked = _serve(scenario)
    assert _code(without_draft) == "INVALID_DRAFT_TOKEN", without_draft
    assert set(preview) == {"draft_id", "draft_hash", "draft_token", "path", "relation_disposition",
                            "reviewed_none_required", "relation_review_hash", "relation_candidates",
                            "candidates_truncated"}
    assert (preview["relation_disposition"], preview["reviewed_none_required"]) == ("missing", False)
    assert preview["relation_review_hash"] == preview["draft_hash"]
    assert committed["path"] == preview["path"] and committed["already_committed"] is False, committed
    assert parked["status"] == "draft" and parked["content_hash"] == _hash(vault, committed["path"]), parked
    assert "status: draft" in (vault / committed["path"]).read_text(encoding="utf-8")
    assert len(_notes_named(vault, "Tide tables")) == 1


def test_a_preview_writes_nothing(vault):
    """A preview that saves the note, so the caller's later commit makes a second one."""

    async def scenario(call, client):
        return await call("notes.create", {"title": "Tide tables", "text": TEXT, "validate_only": True})

    preview = _serve(scenario)
    assert preview["path"].endswith("Tide tables.md")
    assert _notes_named(vault, "Tide tables") == []


def test_a_create_reply_and_its_replays_carry_their_fields_and_the_hash_of_the_file_written(vault):
    """A reply with fields outside its contract, a resend that makes a second note, or a hash the caller did not write."""

    async def scenario(call, client):
        preview, committed = await _create(call, "Tide tables")
        written = _hash(vault, committed["path"])
        commit = {
            "title": "Tide tables", "text": TEXT,
            **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
            "relation_review_reason": REVIEW_REASON,
        }
        resent = await call("notes.create", commit, key="another-key")
        _edit_on_disk(vault, committed["path"], "an hour", "two hours")
        after_edit = await call("notes.create", commit, key="a-third-key")
        bound = await call("notes.set_status", {"path": committed["path"], "expected_hash": after_edit["content_hash"],
                                                "status": "draft", "why": "Park it."})
        return committed, written, resent, after_edit, bound

    committed, written, resent, after_edit, bound = _serve(scenario)
    assert set(committed) == CREATE_REPLY, committed
    assert committed["content_hash"] == written and committed["already_committed"] is False
    assert set(resent) == CREATE_REPLY, resent
    assert resent["already_committed"] is True
    assert (resent["path"], resent["ref"], resent["content_hash"]) == (
        committed["path"], committed["ref"], written)
    assert set(after_edit) == CREATE_REPLY | {"current_content_hash"}, after_edit
    assert after_edit["content_hash"] == written
    assert after_edit["current_content_hash"] == _hash(vault, committed["path"]) != written
    assert _code(bound) == "STALE_EDIT", bound
    assert len(_notes_named(vault, "Tide tables")) == 1


def test_a_resent_supersede_returns_its_successor_and_not_a_stale_refusal(vault):
    """A landed supersede whose resend refuses as stale, so the caller thinks it failed and writes again."""

    async def scenario(call, client):
        read = await call("notes.read", {"path": LINKED})
        arguments = {"path": LINKED, "expected_hash": read["content_hash"], "note_type": "insight",
                     "title": "Rank fusion revisited", "text": TEXT}
        preview = await call("notes.supersede", {**arguments, "validate_only": True})
        commit = {**arguments, **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
                  "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                  "relation_review_reason": REVIEW_REASON}
        first = await call("notes.supersede", commit)
        again = await call("notes.supersede", commit)
        retired = await call("notes.set_status", {"path": LINKED, "expected_hash": _hash(vault, LINKED),
                                                  "status": "active", "why": "Bring it back."})
        return first, again, retired

    first, again, retired = _serve(scenario)
    assert set(first) == set(again) == SUPERSEDE_REPLY, (first, again)
    assert first["content_hash"] == _hash(vault, first["path"]) and first["already_committed"] is False
    assert again["already_committed"] is True, again
    assert {key: again[key] for key in ("path", "ref", "content_hash", "old_path", "old_ref")} == {
        key: first[key] for key in ("path", "ref", "content_hash", "old_path", "old_ref")}
    assert "current_content_hash" not in again
    assert len(_notes_named(vault, "Rank fusion revisited")) == 1
    assert _code(retired) == "ALREADY_SUPERSEDED", retired


def test_a_status_change_resent_with_its_key_returns_the_first_reply(vault):
    """A resend that runs the change again, so the caller reads a different hash than the one it holds."""

    async def scenario(call, client):
        arguments = {"path": LINKED, "expected_hash": _hash(vault, LINKED), "status": "draft", "why": "Park it."}
        return await call("notes.set_status", arguments, key="k-status"), await call(
            "notes.set_status", arguments, key="k-status")

    first, again = _serve(scenario)
    assert set(first) == STATUS_REPLY, first
    assert first["status"] == "draft" and first["content_hash"] == _hash(vault, LINKED), first
    assert again == first


def _lose_the_next_terminal(monkeypatch) -> None:
    """The next commit lands, but the writer cannot record its reply, so only its portable receipt survives."""
    original = writer_lease.IdempotencyStore._persist_canonically_committed
    lost = []

    def fail_once(self, *args, **kwargs):
        if not lost:
            lost.append(True)
            raise sqlite3.OperationalError("the reply store failed after the commit")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", fail_once)


def test_a_reply_that_only_the_receipt_kept_carries_its_fields_and_the_hash_of_the_file_written(vault, monkeypatch):
    """A resend after a lost reply that answers with no path or hash, so the caller cannot bind its next write."""

    async def scenario(call, client):
        replies = {}
        preview = await call("notes.create", {"title": "Harbour tides", "text": TEXT, "validate_only": True})
        create = {"title": "Harbour tides", "text": TEXT,
                  **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
                  "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                  "relation_review_reason": REVIEW_REASON}
        _lose_the_next_terminal(monkeypatch)
        replies["create_lost"] = await call("notes.create", create, key="k-create")
        replies["create"] = await call("notes.create", create, key="k-create")
        replies["create_written"] = _hash(vault, replies["create"]["path"])

        status = {"path": replies["create"]["path"], "expected_hash": replies["create"]["content_hash"],
                  "status": "draft", "why": "Park it."}
        _lose_the_next_terminal(monkeypatch)
        replies["status_lost"] = await call("notes.set_status", status, key="k-status")
        replies["status"] = await call("notes.set_status", status, key="k-status")
        replies["status_written"] = _hash(vault, status["path"])

        supersede = {"path": LINKED, "expected_hash": _hash(vault, LINKED), "note_type": "insight",
                     "title": "Rank fusion revisited", "text": TEXT}
        preview = await call("notes.supersede", {**supersede, "validate_only": True})
        supersede |= {**{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
                      "relation_disposition": "reviewed_none",
                      "relation_review_hash": preview["relation_review_hash"], "relation_review_reason": REVIEW_REASON}
        _lose_the_next_terminal(monkeypatch)
        replies["supersede_lost"] = await call("notes.supersede", supersede, key="k-supersede")
        replies["supersede"] = await call("notes.supersede", supersede, key="k-supersede")
        replies["supersede_written"] = _hash(vault, replies["supersede"]["path"])
        replies["supersede_again"] = await call("notes.supersede", supersede, key="k-supersede")
        return replies

    replies = _serve(scenario)
    for name in ("create_lost", "status_lost", "supersede_lost"):
        assert _code(replies[name]) == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", replies[name]
    assert set(replies["create"]) == CREATE_REPLY, replies["create"]
    assert replies["create"]["content_hash"] == replies["create_written"]
    assert set(replies["status"]) == STATUS_REPLY, replies["status"]
    assert replies["status"]["content_hash"] == replies["status_written"] != replies["create_written"]
    assert replies["status"]["status"] == "draft"
    assert set(replies["supersede"]) == SUPERSEDE_REPLY, replies["supersede"]
    assert replies["supersede"]["content_hash"] == replies["supersede_written"]
    assert replies["supersede_again"] == replies["supersede"]
    assert len(_notes_named(vault, "Harbour tides")) == len(_notes_named(vault, "Rank fusion revisited")) == 1


def test_a_lost_supersede_reply_after_an_edit_of_its_successor_replays_the_draft(vault, monkeypatch):
    """A resend after a lost supersede reply and an edit of the successor that says only that the save is stored."""

    async def scenario(call, client):
        supersede = {"path": LINKED, "expected_hash": _hash(vault, LINKED), "note_type": "insight",
                     "title": "Rank fusion revisited", "text": TEXT}
        preview = await call("notes.supersede", {**supersede, "validate_only": True})
        supersede |= {**{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
                      "relation_disposition": "reviewed_none",
                      "relation_review_hash": preview["relation_review_hash"], "relation_review_reason": REVIEW_REASON}
        _lose_the_next_terminal(monkeypatch)
        lost = await call("notes.supersede", supersede, key="k-supersede")
        written = _hash(vault, preview["path"])
        _edit_on_disk(vault, preview["path"], "harbour tide table", "harbour tide chart")
        return lost, written, await call("notes.supersede", supersede, key="k-supersede")

    lost, written, again = _serve(scenario)
    assert _code(lost) == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", lost
    assert set(again) == SUPERSEDE_REPLY | {"current_content_hash"}, again
    assert again["already_committed"] is True and again["old_path"] == LINKED, again
    assert again["content_hash"] == written != again["current_content_hash"] == _hash(vault, again["path"])


def test_a_lost_reply_that_the_vault_no_longer_proves_says_the_save_is_stored(vault, monkeypatch):
    """A resend after a lost reply that answers with no fields as if it were the whole reply."""

    async def scenario(call, client):
        _, committed = await _create(call, "Harbour tides")
        status = {"path": committed["path"], "expected_hash": committed["content_hash"], "status": "draft",
                  "why": "Park it."}
        _lose_the_next_terminal(monkeypatch)
        await call("notes.set_status", status, key="k-status")
        # The owner's editor drops the history entry that proves the written hash.
        for entry in (vault / "Knowledge Base/_Compiled/history").rglob("*.json"):
            entry.unlink()
        return await call("notes.set_status", status, key="k-status")

    again = _serve(scenario)
    assert _code(again) == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", again
    assert "only its reply was lost" in json.dumps(again), again


def test_rest_and_cli_write_replies_carry_only_their_contract_fields(vault, monkeypatch, capsys):
    """A door that adds its own state to a write reply, so an integrator's closed reply parser breaks there."""
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="test-key")

    def rest(command: str, body: dict) -> dict:
        response = client.post(f"/api/{command}", json=body, headers={"Authorization": "Bearer test-key"})
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def cli(command: str, body: dict) -> dict:
        argv = [command]
        for name, value in body.items():
            argv += [f"--{name.replace('_', '-')}"] + ([] if value is True else [value])
        assert main([*argv, "--json"]) == 0
        return json.loads(capsys.readouterr().out.strip().splitlines()[-1])["data"]

    try:
        for send, title in ((rest, "Tide tables"), (cli, "Harbour log")):
            preview = send("create_guarded_note", {"title": title, "text": TEXT, "validate_only": True})
            committed = send("create_guarded_note", {
                "title": title, "text": TEXT, **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
                "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                "relation_review_reason": REVIEW_REASON,
            })
            assert set(committed) == CREATE_REPLY, committed
            assert committed["content_hash"] == _hash(vault, committed["path"])
            parked = send("set_guarded_note_status", {"path": committed["path"], "expected_hash": committed["content_hash"],
                                                      "status": "draft", "why": "Park it."})
            assert set(parked) == STATUS_REPLY, parked
            assert parked["content_hash"] == _hash(vault, committed["path"]) != committed["content_hash"]
    finally:
        writer_lease.reset_managers_for_tests()


def test_a_note_that_needs_a_term_refuses_with_its_preparation(vault):
    """A service write that invents a vocabulary term, a decision that only the owner makes."""
    registry = vault / "Knowledge Base/_Schema/source-taxonomy.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("domains:\n  health:\n    path_label: Health\n", encoding="utf-8")

    async def scenario(call, client):
        return await call("notes.create", {
            "title": "Wealth trial", "text": "## Hypothesis\n\nA bounded trial.\n", "note_type": "experiment",
            "domain": "wealth", "started": "2026-05-18", "duration": "one day", "validate_only": True,
        })

    refused = _serve(scenario)
    assert _code(refused) == "VOCABULARY_DECISION_REQUIRED", refused
    assert "evidence_fingerprint" in json.dumps(refused["error"]["diagnostics"]["vocabulary_preparation"]), refused
    assert _notes_named(vault, "Wealth trial") == []


def test_a_status_change_sets_only_a_status_that_the_type_declares(vault):
    """A status the type does not know, or a superseded status that leaves no successor link."""
    before = (vault / LINKED).read_bytes()

    async def scenario(call, client):
        expected = _hash(vault, LINKED)
        undeclared = await call("notes.set_status", {"path": LINKED, "expected_hash": expected,
                                                     "status": "concluded", "why": "Done."})
        superseded = await call("notes.set_status", {"path": LINKED, "expected_hash": expected,
                                                     "status": "superseded", "why": "Replaced."})
        return undeclared, superseded

    undeclared, superseded = _serve(scenario)
    assert _code(undeclared) == "INVALID_NOTE" and "status" in undeclared["error"]["message"], undeclared
    assert _code(superseded) == "INVALID_NOTE", superseded
    assert (vault / LINKED).read_bytes() == before


def test_a_restore_needs_no_relation_review(vault):
    """A retired note without a link comes back with a warning, and its reviewed twin without one."""

    async def scenario(call, client):
        parked = await call("notes.set_status", {"path": LINKED, "expected_hash": _hash(vault, LINKED),
                                                 "status": "draft", "why": "Park it."})
        related = await call("notes.set_status", {"path": LINKED, "expected_hash": parked["content_hash"],
                                                  "status": "active", "why": "Bring it back."})
        _, trial = await _create(call, "Tide trial", "## Hypothesis\n\nTides shift in spring.\n",
                                 note_type="experiment", domain="health", started="2026-05-18", duration="one day")
        archived = await call("notes.set_status", {"path": trial["path"], "expected_hash": trial["content_hash"],
                                                   "status": "archived", "why": "The trial ended."})
        unreviewed = await call("notes.set_status", {"path": trial["path"], "expected_hash": archived["content_hash"],
                                                     "status": "active", "why": "Resume it."})
        # Each stop needs bytes of its own, and the second in `updated` is all that tells this one from the first.
        await asyncio.sleep(1.1)
        again = await call("notes.set_status", {"path": trial["path"], "expected_hash": unreviewed["content_hash"],
                                                "status": "archived", "why": "The trial paused."})
        reviewed = await call("notes.set_status", {
            "path": trial["path"], "expected_hash": again["content_hash"], "status": "active",
            "why": "Resume it.", "relation_disposition": "reviewed_none", "relation_review_reason": REVIEW_REASON,
        })
        return related, archived, unreviewed, reviewed

    related, archived, unreviewed, reviewed = _serve(scenario)
    assert related.get("status") == "active", related
    assert archived.get("status") == "archived", archived
    assert unreviewed.get("status") == "active", unreviewed
    assert semantic_contract.UNLINKED_DETAIL in unreviewed["warnings"], unreviewed
    assert semantic_contract.UNLINKED_DETAIL not in reviewed.get("warnings", []), reviewed
    assert reviewed.get("status") == "active", reviewed


def test_a_text_over_the_bound_refuses_and_one_at_the_bound_previews(vault, monkeypatch):
    """A note body that the leaf parses and stores at any size, past the cell's published bound."""
    monkeypatch.setattr(guarded_notes, "MAX_TEXT_BYTES", 2048)
    body = "## Observations\n\n- [finding] Tides.\n"
    at_bound = body + "x" * (2048 - len(body.encode("utf-8")) - 1) + "\n"

    async def scenario(call, client):
        over = await call("notes.create", {"title": "Tide tables", "text": at_bound + "x", "validate_only": True})
        at = await call("notes.create", {"title": "Tide tables", "text": at_bound, "validate_only": True})
        return over, at

    over, at = _serve(scenario)
    assert _code(over) == "CONTENT_TOO_LARGE", over
    assert "draft_token" in at, at


def test_a_busy_cell_refuses_a_guarded_write_and_queues_nothing(vault, monkeypatch):
    """A guarded write queued behind a busy cell, to land later on a version its caller never read."""
    with held_boundary(vault, monkeypatch, release_when_refused=False) as held:
        async def scenario(call, client):
            return await call("notes.set_status", {"path": LINKED, "expected_hash": _hash(vault, LINKED),
                                                   "status": "draft", "why": "Park it."}, key="k-busy")

        refused = _serve(scenario)
        held.release.set()
    assert _code(refused) in {"MUTATION_BUSY", "MUTATION_WARMING"}, refused
    assert "status: active" in (vault / LINKED).read_text(encoding="utf-8")
    store = write_intake.store_path(vault)
    if store.exists():
        with sqlite3.connect(store) as connection:
            assert connection.execute("SELECT count(*) FROM intake").fetchone() == (0,)


def test_a_restricted_connector_is_refused_before_its_hash_is_compared(configured_boundary, vault):
    """A supersede or status change whose stale-hash answer tells a fenced client what a page it may not write holds."""
    _, authenticate = configured_boundary
    authority = state_migration.assert_offline_migration_authority(source="isolated guarded note stop window")
    state_migration.arm_connector_boundary_offline(vault, authority=authority)
    supersede = next(command for command in commands.PRODUCT_COMMANDS if command.name == "supersede_guarded_note")
    set_status = next(command for command in commands.PRODUCT_COMMANDS if command.name == "set_guarded_note_status")
    before = (vault / PUBLIC).read_bytes()
    refused = []
    with principal.request_scope(authenticate("limited")):
        for command, arguments in (
            (supersede, {"title": "Public revisited", "text": TEXT, "note_type": "insight"}),
            (set_status, {"status": "draft", "why": "Park it."}),
        ):
            with pytest.raises(ValueError) as error:
                writer_lease.invoke_command(command, vault, path=PUBLIC, expected_hash="0" * 64, **arguments)
            refused.append(str(error.value).split(":", 1)[0])
    assert refused == ["WRITE_REFUSED", "WRITE_REFUSED"]
    assert (vault / PUBLIC).read_bytes() == before
    assert _notes_named(vault, "Public revisited") == []


def test_a_queued_agent_edit_that_lands_after_the_read_refuses_the_guarded_write(vault, monkeypatch):
    """A guarded write that lands over an agent's edit that waited in the intake while its caller read the note."""
    from test_write_intake import _command, _Hold, _send, _wait_for_state

    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.3")
    config = writer_lease.LeaseConfig(state_dir=vault.parent / "state")
    writer = writer_lease.LeaseManager(config, mutation_timeout_seconds=0.05)
    monkeypatch.setattr(writer_lease, "get_manager", lambda: writer)
    read_note = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_guarded_note")
    set_status = next(command for command in commands.PRODUCT_COMMANDS if command.name == "set_guarded_note_status")
    write_intake.start(vault)
    try:
        with _Hold(writer_lease.LeaseManager(config), vault):
            queued = _send(_command("edit_memory"), vault, {
                "path": LINKED, "why": "A later benchmark.",
                "operation": {"kind": "replace_string", "old_string": "more robust", "new_string": "much more robust"},
            })
            read = _send(read_note, vault, {"path": LINKED})
        _wait_for_state(vault, queued["queued_write"]["ref"], "applied")
        with pytest.raises(ValueError, match="STALE_EDIT"):
            _send(set_status, vault, {"path": LINKED, "expected_hash": read["content_hash"],
                                      "status": "draft", "why": "Park it."})
    finally:
        write_intake.stop(vault)
        writer_lease.reset_managers_for_tests()
    assert "much more robust" in (vault / LINKED).read_text(encoding="utf-8")
    assert "status: active" in (vault / LINKED).read_text(encoding="utf-8")
