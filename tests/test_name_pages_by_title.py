"""An agent names a page by its title or a short id wherever a tool takes a page path.

The end-to-end test drives the real MCP server over a temporary vault. The restricted-caller test
drives the dispatcher a connector uses. The unit tests cover the branches the workflow does not.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest
from _public_call import public_call
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from fastmcp import Client
from test_collection_store_migration import env as store_env  # noqa: F401
from test_derived_identifier_egress import (
    _WITHHELD_TARGET,
    _WRITE_SCOPE,
    NOTES,
    WITHHELD_DIR,
    _call,
    _materialize,
    _page,
    _principal,
    _reset,
    _write_door_fixture,
)

from evermatter import (
    call_ledger,
    capabilities,
    cli_ops,
    command_surface,
    commands,
    find,
    page_ids,
    page_names,
    writer_lease,
)
from evermatter import server as server_module
from evermatter import vault as vault_module
from evermatter.governance.principal import request_scope

_ID = re.compile(r"[a-z2-7]{7}\.[a-z2-7]{4}")


@pytest.fixture
def build(vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    yield lambda: server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


async def _tool(client: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(*public_call(name, arguments), raise_on_error=False)
    assert result.structured_content is not None
    return result.structured_content


def _new_note(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "content": (
            f"# {title}\n\n## Observations\n\n"
            "- [operating constraint] Keep retries bounded #reliability\n"
        ),
        "type": "insight",
        "unlinked_reason": "standalone",
    }


def _replace(old: str, new: str) -> dict[str, Any]:
    return {"action": "replace_text", "old_text": old, "new_text": new}


def test_an_agent_names_pages_by_title_and_id_end_to_end(build) -> None:
    async def run() -> None:
        async with Client(build()) as client:
            created = await _tool(client, "create_note", _new_note("Retry policy"))
            assert created["user_summary"].startswith("Saved -> Retry policy (")
            assert created["title"] == "Retry policy"
            assert _ID.fullmatch(created["id"])
            assert "path" not in created

            # A page created a second ago resolves by its title, and read replies carry the same id.
            read = await _tool(client, "read_page", {"page": "Retry policy"})
            assert "Keep retries bounded" in read["body"]
            assert read["id"] == created["id"]

            # An edit names the page by its id: the id is also the version the edit is checked against.
            edited = await _tool(
                client,
                "edit_note",
                {"note": created["id"], **_replace("bounded", "capped"), "why": "tighten"},
            )
            assert edited["title"] == "Retry policy"
            head = created["id"].partition(".")[0]
            assert edited["id"].startswith(f"{head}.") and edited["id"] != created["id"]

            # An id for a version the page moved past refuses with the current id.
            # One retry using that refusal's own arguments succeeds.
            stale_call = {"note": created["id"], **_replace("capped", "limited"), "why": "tighten"}
            refused = await _tool(client, "edit_note", stale_call)
            assert refused["error"]["code"] == "STALE_EDIT"
            assert edited["id"] in refused["error"]["message"]
            fix = refused["error"]["retry"]["arguments"]
            assert fix["note"] == edited["id"]
            retried = await _tool(client, "edit_note", {**stale_call, **fix})
            assert retried["title"] == "Retry policy"
            assert "path" not in retried

            # An edit by title takes the page as it is now and needs no id.
            by_title = await _tool(
                client,
                "edit_note",
                {"note": "Retry policy", **_replace("limited", "bounded"), "why": "restore"},
            )
            assert by_title["title"] == "Retry policy"

            # The tag writer compares the id's version too: the version before `by_title`
            # is refused, and the version it left is taken.
            tag = {"action": "set_tags", "tags": ["ops"], "why": "tag"}
            stale_tag = await _tool(client, "edit_note", {"note": retried["id"], **tag})
            assert stale_tag["error"]["code"] == "STALE_EDIT"
            patched = await _tool(client, "edit_note", {"note": by_title["id"], **tag})
            assert patched["title"] == "Retry policy"

            # Two pages share the title: the refusal offers both, the picked id resolves.
            await _tool(client, "create_note", _new_note("Retry policy"))
            ambiguous = await _tool(client, "read_page", {"page": "Retry policy"})
            error = ambiguous["error"]
            assert error["code"] == "AMBIGUOUS_REFERENCE"
            assert "2 pages are titled “Retry policy”." in error["message"]
            assert error["message"].endswith("Nothing was read or changed.")
            assert [set(row) for row in error["candidates"]] == [
                {"title", "type", "date", "id"}
            ] * 2
            assert error["retry"]["arguments"]["page"] == "<id>"
            picked = await _tool(client, "read_page", {"page": error["candidates"][0]["id"]})
            assert picked["id"] == error["candidates"][0]["id"]

    asyncio.run(run())


def test_records_receipts_name_the_item_after_save_and_edit(build) -> None:
    from lifecycle_fixtures import RECORDS_PATH, records_manifest

    async def run() -> None:
        async with Client(build()) as client:
            manifest = records_manifest(join=False).replace(
                "  fields:\n", "  fields:\n    condition: {type: string}\n",
            )
            await _tool(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": RECORDS_PATH, "manifest_text": manifest,
                "why": "Track dispatch", "scaffold": True,
            }})
            selector = {"collection": RECORDS_PATH, "why": "Track dispatch"}
            saved = await _tool(client, "add_record", {**selector, "item": {
                "occurred_on": "2026-02-01", "title": "Panel shipment", "event_type": "dispatch",
            }})
            rows = (await _tool(client, "query_records", {"collection": RECORDS_PATH}))["rows"]
            updated = await _tool(client, "edit_record", {
                **selector, "record": rows[0]["id"], "changes": {"condition": "intact"},
            })

            assert saved["user_summary"].startswith("Saved 2026-02-01, Panel shipment, dispatch in Delivery events (")
            assert updated["user_summary"].startswith("Updated Panel shipment in Delivery events (")
            assert saved["paths"] == updated["paths"]

    asyncio.run(run())


def test_planning_receipt_names_the_item(build) -> None:
    from lifecycle_fixtures import PLANNING_PATH, planning_manifest

    async def run() -> None:
        async with Client(build()) as client:
            await _tool(client, "manage_memory", {"operation": "plans.create", "arguments": {
                "manifest_path": PLANNING_PATH, "manifest_text": planning_manifest(),
                "why": "Track the installation", "scaffold": True,
            }})
            saved = await _tool(client, "add_plan_item", {
                "collection": PLANNING_PATH, "item": {"title": "Install the panel"},
                "why": "Track the installation",
            })

            item = (await _tool(client, "query_plan_items", {"collection": PLANNING_PATH}))["rows"][0]
            edited = await _tool(client, "edit_plan_item", {
                "collection": PLANNING_PATH, "plan_item": item["id"], "why": "Record the mounting points",
                "body": "Use the lower frame anchors.",
            })

            assert saved["user_summary"].startswith("Saved Install the panel in Delivery plan (")
            assert edited["user_summary"].startswith("Updated Install the panel in Delivery plan (")
            assert saved["paths"] == edited["paths"]

    asyncio.run(run())


def test_episode_receipt_names_the_saved_source(build) -> None:
    async def run() -> None:
        async with Client(build()) as client:
            saved = await _tool(client, "save_episode", {
                "subject": "Panel installation",
                "summary": "Checked the fit before fastening.",
                "worked_on": ["Verified the panel alignment."],
            })
            assert saved["user_summary"].startswith("Saved -> Panel installation (")
            assert saved["path"].endswith(".md")

    asyncio.run(run())


def test_file_receipt_names_the_committed_crlf_title(vault) -> None:
    from evermatter.governance import egress
    from evermatter.governance.principal import owner_principal

    path = "Knowledge Base/Records/item.md"
    page = vault / path
    page.parent.mkdir(exist_ok=True)
    raw = b"---\r\ntitle: Panel shipment\r\n---\r\n\r\nFirst line\r\nSecond line\r\n"
    page.write_bytes(raw)
    result = {
        "user_summary": f"Updated -> {path} (personal Evermatter)",
        "paths": [path],
        "item_key": "9a891855-83ed-4d53-958a-922c704a449b",
        "after_item_hash": vault_module.content_hash(raw.decode()),
    }

    with request_scope(owner_principal()):
        filtered = egress.filter_withheld_entries(vault, result, _item_receipt=True)
        assert filtered["user_summary"] == "Updated -> Panel shipment (personal Evermatter)"
        page.write_bytes(raw.replace(b"Panel shipment", b"Moved on"))
        assert egress.filter_withheld_entries(vault, result, _item_receipt=True) == result


def test_a_replayed_row_receipt_reads_the_title_field_as_it_is_now_and_a_row_the_caller_cannot_read_stays_unnamed(
    build, vault, monkeypatch,
) -> None:
    from lifecycle_fixtures import RECORDS_PATH, records_manifest

    from evermatter import access, reply_names

    label_for = reply_names._label

    def exclude_row_during_projection(manifest, item):
        label = label_for(manifest, item)
        assert label == "Warehouse alias"
        access.access_config_path(vault).write_text(
            "excluded: [Records/Deliveries/Events]\n", encoding="utf-8",
        )
        return label

    async def run() -> None:
        async with Client(build()) as client:
            manifest = records_manifest(join=False).replace(
                "item_schema:\n", "item_presentation:\n  version: 1\n  title: label\nitem_schema:\n",
            ).replace("[occurred_on, title, event_type]", "[occurred_on, label, event_type]").replace(
                "    title:\n", "    alternate: {type: string}\n    label:\n",
            )
            await _tool(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": RECORDS_PATH, "manifest_text": manifest,
                "why": "Track dispatch", "scaffold": True,
            }})
            arguments = {"collection": RECORDS_PATH, "why": "Track dispatch", "item": {
                "occurred_on": "2026-02-01", "label": "Panel shipment",
                "alternate": "Warehouse alias", "event_type": "dispatch",
            }}
            call = public_call("add_record", arguments)
            meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: "dispatch-shipment"}
            saved = (await client.call_tool(*call, meta=meta)).structured_content
            assert saved["user_summary"].startswith("Saved Panel shipment in Delivery events (")
            path = saved["paths"][0]
            committed = (vault / path).read_bytes()

            declaration = vault / RECORDS_PATH
            text = declaration.read_text(encoding="utf-8")
            declaration.write_text(text.replace("  title: label\n", "  title: alternate\n"), encoding="utf-8")
            replay = (await client.call_tool(*call, meta=meta)).structured_content
            assert replay["user_summary"].startswith("Saved Warehouse alias in Delivery events (")
            assert replay["after_item_hash"] == saved["after_item_hash"]

            with monkeypatch.context() as patch:
                patch.setattr(reply_names, "_label", exclude_row_during_projection)
                excluded = (await client.call_tool(*call, meta=meta)).structured_content
            assert excluded["user_summary"].startswith("Saved a row in Delivery events (")
            assert path not in excluded["user_summary"]
            assert excluded["item_key"] == saved["item_key"]
            assert excluded["after_item_hash"] == saved["after_item_hash"]
            access.access_config_path(vault).write_text("readonly: []\n", encoding="utf-8")
            configured = (await client.call_tool(*call, meta=meta)).structured_content
            assert configured["user_summary"] == replay["user_summary"]
            assert (vault / path).read_bytes() == committed

    asyncio.run(run())


@pytest.mark.parametrize("refused_at", [1, 2], ids=["initial-read", "guard-recheck"])
def test_receipt_sharing_refusal_uses_one_attempt(vault, monkeypatch, refused_at) -> None:
    from evermatter.governance import egress
    from evermatter.governance.principal import owner_principal

    path = "Knowledge Base/Records/item.md"
    page = vault / path
    page.parent.mkdir(exist_ok=True)
    raw = b"---\ntitle: Panel shipment\n---\n"
    page.write_bytes(raw)
    receipt = {
        "user_summary": f"Saved -> {path} (personal Evermatter)",
        "paths": [path],
        "item_key": "9a891855-83ed-4d53-958a-922c704a449b",
        "after_item_hash": vault_module.content_hash(raw.decode()),
    }
    original_read = vault_module._read_bounded_guarded_snapshot
    original_platform = vault_module._uses_windows_guarded_reader
    attempts = 0

    def read_shared_file(root, target, limit):
        nonlocal attempts
        attempts += 1
        if attempts == refused_at:
            cause = PermissionError("file is in use")
            cause.winerror = 32
            raise vault_module.PathGuardError("PATH_GUARD_IO", "guarded content could not be opened") from cause
        with monkeypatch.context() as patch:
            patch.setattr(vault_module, "_uses_windows_guarded_reader", original_platform)
            return original_read(root, target, limit)

    monkeypatch.setattr(vault_module, "_uses_windows_guarded_reader", lambda: True)
    monkeypatch.setattr(vault_module, "_read_bounded_guarded_snapshot", read_shared_file)
    with request_scope(owner_principal()):
        assert egress.filter_withheld_entries(vault, receipt, _item_receipt=True) == receipt
    assert attempts == refused_at


def test_receipt_does_not_wait_on_a_held_governance_lock(build, vault, monkeypatch) -> None:
    from lifecycle_fixtures import RECORDS_PATH, records_manifest

    from evermatter import reserved_paths
    from evermatter.governance import egress, store

    read_title = egress.committed_item_title
    observed = threading.Event()

    def read_while_locked(root, path, version):
        acquired, release, expired = threading.Event(), threading.Event(), threading.Event()

        def hold():
            with (
                reserved_paths._subsystem_authority_scope("governance.store"),
                reserved_paths._identity_coordination_scope(
                    vault, descriptor_ids=("governance-store",), identity_may_change=False,
                ),
            ):
                acquired.set()
                if not release.wait(3):
                    expired.set()

        holder = threading.Thread(target=hold)
        holder.start()
        try:
            assert acquired.wait(3)
            assert (vault / path).is_file()
            title = read_title(root, path, version)
            assert not expired.is_set()
            observed.set()
            return title
        finally:
            release.set()
            holder.join(3)

    async def run() -> None:
        async with Client(build()) as client:
            await _tool(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": RECORDS_PATH, "manifest_text": records_manifest(join=False).replace(
                    "  fields:\n", "  fields:\n    condition: {type: string}\n"),
                "why": "Track dispatch", "scaffold": True,
            }})
            store.open_connection(vault).close()
            saved = await _tool(client, "add_record", {"collection": RECORDS_PATH,
                "item": {"occurred_on": "2026-02-01", "title": "Panel shipment", "event_type": "dispatch"},
                "why": "Track dispatch",
            })
            assert saved["user_summary"].startswith("Saved 2026-02-01, Panel shipment, dispatch in Delivery events (")
            rows = (await _tool(client, "query_records", {"collection": RECORDS_PATH}))["rows"]
            monkeypatch.setattr(egress, "committed_item_title", read_while_locked)
            result = await _tool(client, "edit_record", {"collection": RECORDS_PATH, "record": rows[0]["id"],
                "changes": {"condition": "intact"}, "why": "Note the condition",
            })
            assert observed.is_set()
            assert result["outcome"] == "committed"
            assert result["user_summary"].startswith("Updated Panel shipment in Delivery events (")

    asyncio.run(run())


def test_sqlite_write_names_its_row_and_collection(store_env, capsys, monkeypatch) -> None:  # noqa: F811
    from conftest import _drain_background_threads
    from test_collection_store_migration import WORK, legacy_vault, migrate, printed

    root = legacy_vault(store_env)
    assert migrate(root, "prepare", operator=False) == 0
    printed(capsys)
    assert migrate(root, "apply") == 0
    printed(capsys)
    _drain_background_threads()
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:
            saved = await _tool(client, "add_record", {
                "collection": WORK, "why": "Track dispatch", "item": {"title": "Panel shipment"},
            })
            assert saved["outcome"] == "committed"
            assert saved["user_summary"].startswith("Saved Panel shipment in Work (")
            assert saved["paths"] and saved["item_key"] and saved["after_item_hash"]

    try:
        asyncio.run(run())
    finally:
        writer_lease.reset_managers_for_tests()


def test_a_restricted_caller_cannot_tell_a_withheld_title_from_an_unknown_one(
    tmp_path: Path,
) -> None:
    open_pages = {
        f"{NOTES}/shared.md": _page("Shared plan", "Visible twin.", type="insight"),
        f"{NOTES}/open.md": _page("Open plan", "Visible text.", type="insight"),
    }
    withheld_pages = {
        f"{WITHHELD_DIR}/shared.md": _page("Shared plan", "Withheld twin.", type="insight"),
        f"{WITHHELD_DIR}/secret.md": _page("Secret plan", "Withheld text.", type="insight"),
    }
    vaults = {
        "without": _materialize(tmp_path / "without" / "vault", dict(open_pages), "external"),
        "with": _materialize(
            tmp_path / "with" / "vault", {**open_pages, **withheld_pages}, "external"
        ),
    }

    answers = {
        name: {
            title: _call(vault, _principal("external"), "read_memory", path=title)
            for title in ("Secret plan", "Shared plan", "Nonexistent plan")
        }
        for name, vault in vaults.items()
    }

    # A title only withheld pages hold refuses as the vault without those pages refuses it.
    assert answers["with"]["Secret plan"] == answers["without"]["Secret plan"]
    # A withheld page of the same title neither makes the title ambiguous nor is a candidate.
    assert answers["with"]["Shared plan"] == answers["without"]["Shared plan"]
    assert "Visible twin." in answers["with"]["Shared plan"]["body"]
    # And an unknown title refuses in the same shape.
    assert answers["with"]["Secret plan"].keys() == answers["with"]["Nonexistent plan"].keys()


def test_a_restricted_mcp_caller_gets_named_replies_as_if_the_withheld_pages_were_absent(
    build, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    open_pages = {
        f"{NOTES}/shared.md": _page("Shared plan", "Visible twin.", type="insight"),
        f"{NOTES}/open.md": _page("Open plan", "Visible text.", type="insight"),
    }
    withheld_pages = {
        f"{WITHHELD_DIR}/shared.md": _page("Shared plan", "Withheld twin.", type="insight"),
        f"{WITHHELD_DIR}/secret.md": _page("Secret plan", "Withheld text.", type="insight"),
    }

    def server_vault(name: str, files: dict[str, str]) -> Path:
        # The server needs a real vault (schema and state), which the bare twin vaults above lack.
        root = tmp_path / name / "vault"
        shutil.copytree(FIXTURE_VAULT, root)
        initialize_vault_state_offline(root, source="restricted caller twin vault")
        return _materialize(root, files, "external")

    vaults = {
        "without": server_vault("without", dict(open_pages)),
        "with": server_vault("with", {**open_pages, **withheld_pages}),
    }

    async def tool(mcp, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await mcp.call_tool(name, arguments, run_middleware=False)
        assert result.structured_content is not None
        return result.structured_content

    async def ask(mcp) -> dict[str, Any]:
        return {
            "read": {
                title: await tool(mcp, "read_memory", {"path": title})
                for title in ("Secret plan", "Shared plan", "Nonexistent plan")
            },
            "search": await tool(mcp, "ask_memory", {"query": "plan", "limit": 20}),
        }

    answers = {}
    for name, vault in vaults.items():
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
        writer_lease.reset_managers_for_tests()
        _reset()
        # `run_middleware=False` skips the token check an in-process caller has no token for, and the
        # tool wrapper then runs the command, the egress release and the naming pass as this principal.
        with request_scope(_principal("external")):
            answers[name] = asyncio.run(ask(build()))

    # The naming pass runs after egress, so it must not name a page the filter dropped.
    assert answers["with"]["read"] == answers["without"]["read"]
    assert "Visible twin." in answers["with"]["read"]["Shared plan"]["body"]
    assert _ID.fullmatch(answers["with"]["read"]["Shared plan"]["id"])
    assert answers["with"]["read"]["Secret plan"].keys() == answers["with"]["read"]["Nonexistent plan"].keys()
    hits = answers["with"]["search"]["result"]["hits"]
    # Corpus statistics reorder hits between the twins, so compare the hits and not their order.
    by_id = {hit["id"]: hit for hit in hits}
    assert by_id == {hit["id"]: hit for hit in answers["without"]["search"]["result"]["hits"]}
    assert "Withheld" not in json.dumps(hits)
    assert {"Shared plan", "Open plan"} <= {hit["title"] for hit in hits}
    assert all(_ID.fullmatch(hit["id"]) and "path" not in hit for hit in hits)


async def _keyed(
    client: Client, name: str, arguments: dict[str, Any], key: str
) -> dict[str, Any]:
    meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: key}
    result = await client.call_tool(*public_call(name, arguments), meta=meta, raise_on_error=False)
    assert result.structured_content is not None
    return result.structured_content


async def _overwrite_is_refused(client: Client, guard: str) -> None:
    """An edit that names the version `guard` is refused once another writer has changed the page."""
    refused = await _tool(
        client,
        "edit_note",
        {"note": guard, **_replace("limited", "dropped"), "why": "overwrite"},
    )
    assert refused["error"]["code"] == "STALE_EDIT"


def test_a_replayed_write_names_the_version_it_wrote_not_the_page_as_it_is_now(build) -> None:
    async def run() -> None:
        async with Client(build()) as client:
            created = await _tool(client, "create_note", _new_note("Retry policy"))
            first_edit = {"note": created["id"], **_replace("bounded", "capped"), "why": "tighten"}
            first = await _keyed(client, "edit_note", first_edit, "first-edit-key")
            # Another writer changes the page after the first edit.
            await _keyed(
                client,
                "edit_note",
                {"note": first["id"], **_replace("capped", "limited"), "why": "tighten more"},
                "second-edit-key",
            )

            replayed = await _keyed(client, "edit_note", first_edit, "first-edit-key")
            assert replayed["id"] == first["id"]

            # The id of the replayed reply cannot guard an edit of the other writer's version.
            await _overwrite_is_refused(client, replayed["id"])

    asyncio.run(run())


def test_a_replayed_create_names_the_version_it_wrote_not_the_page_as_it_is_now(build) -> None:
    async def run() -> None:
        async with Client(build()) as client:
            create = _new_note("Retry policy")
            created = await _keyed(client, "create_note", create, "create-key")
            # Another writer changes the page after the create.
            await _tool(
                client,
                "edit_note",
                {"note": created["id"], **_replace("bounded", "limited"), "why": "tighten"},
            )

            replayed = await _keyed(client, "create_note", create, "create-key")
            assert replayed["id"] == created["id"]

            # The id of the replayed reply cannot guard an edit of the other writer's version.
            await _overwrite_is_refused(client, replayed["id"])

    asyncio.run(run())


def test_a_replayed_supersede_names_the_successor_it_wrote(build) -> None:
    async def run() -> None:
        async with Client(build()) as client:
            old = await _tool(client, "create_note", _new_note("Retry policy"))
            supersede = {**_new_note("Retry policy v2"), "note": old["id"], "why": "revise"}
            first = await _keyed(client, "supersede_note", supersede, "supersede-key")
            successor = first["pages"][1]
            # Another writer changes the successor after the supersede.
            await _tool(
                client,
                "edit_note",
                {"note": successor["id"], **_replace("bounded", "limited"), "why": "tighten"},
            )

            replayed = await _keyed(client, "supersede_note", supersede, "supersede-key")
            assert replayed["pages"] == first["pages"]

            # The id of the replayed successor cannot guard an edit of the other writer's version.
            await _overwrite_is_refused(client, replayed["pages"][1]["id"])

    asyncio.run(run())


_FAKE_ID = "aaaaaaa.aaaa"


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        (
            "edit_memory",
            {
                "path": _WITHHELD_TARGET,
                "why": "fix",
                "operation": {
                    "kind": "replace_string",
                    "old_string": "Withheld",
                    "new_string": "X",
                    "expected_hash": _FAKE_ID,
                },
            },
        ),
        (
            "observe_memory",
            {
                "path": _WITHHELD_TARGET,
                "operation": "update",
                "unit_ref": "exomem://memory/0192f0a4-6b7c-4d8e-9f10-a1b2c3d4e5f6#finding",
                "expected_hash": _FAKE_ID,
                "expected_fingerprint": "0" * 64,
                "category": "finding",
                "content": "New.",
            },
        ),
    ],
    ids=["edit", "observe"],
)
def test_an_id_guard_does_not_tell_a_restricted_caller_a_withheld_page_exists(
    tmp_path: Path, command: str, arguments: dict[str, Any]
) -> None:
    base, withheld = _write_door_fixture()
    vaults = {
        name: _materialize(tmp_path / name / "vault", files, "external", scope=_WRITE_SCOPE)
        for name, files in (("without", dict(base)), ("with", {**base, **withheld}))
    }

    answers = {
        name: _call(vault, _principal("external"), command, **arguments)
        for name, vault in vaults.items()
    }

    assert answers["with"] == answers["without"]
    assert "STALE" not in json.dumps(answers["with"])


def test_a_frontmatter_id_guard_adds_nothing_a_restricted_caller_learns_of_a_withheld_page(
    tmp_path: Path,
) -> None:
    base, withheld = _write_door_fixture()
    vault = _materialize(
        tmp_path / "vault", {**base, **withheld}, "external", scope=_WRITE_SCOPE
    )
    current = page_names.read_identity(vault, _WITHHELD_TARGET)
    assert current is not None

    def patch(guard: str | None) -> Any:
        operation = {"kind": "patch_frontmatter", "field": "tags", "value": ["x"]}
        if guard is not None:
            operation["expected_hash"] = guard
        return _call(
            vault, _principal("external"), "edit_memory",
            path=_WITHHELD_TARGET, why="fix", operation=operation,
        )

    # This door answers a withheld path differently from an absent one with or without a guard; the
    # guard must change nothing: neither a stale-version answer nor the current id.
    unguarded = patch(None)
    assert patch(_FAKE_ID) == unguarded
    assert patch(current.id) == unguarded
    assert "STALE" not in json.dumps(unguarded) and current.id not in json.dumps(unguarded)


def test_a_visible_page_titled_like_a_withheld_path_is_no_oracle_for_that_path(
    tmp_path: Path,
) -> None:
    visible = {
        f"{NOTES}/lookalike.md": _page("Notes/Withheld/target", "Visible text.", type="insight"),
    }
    vaults = {
        "without": _materialize(tmp_path / "without" / "vault", dict(visible), "external"),
        "with": _materialize(
            tmp_path / "with" / "vault", {**visible, **_write_door_fixture()[1]}, "external",
            scope=_WRITE_SCOPE,
        ),
    }

    answers = {
        name: _call(vault, _principal("external"), "read_memory", path="Notes/Withheld/target")
        for name, vault in vaults.items()
    }

    assert answers["with"] == answers["without"]
    assert "Visible text." in answers["with"]["body"]


def test_a_path_a_title_and_a_short_id_name_pages_in_that_order(tmp_path: Path) -> None:
    root = _materialize(
        tmp_path / "vault",
        {
            f"{NOTES}/alpha.md": _page("Gamma", "Named by its path.", type="insight"),
            f"{NOTES}/beta.md": _page("Notes/alpha.md", "Titled like the path.", type="insight"),
            f"{NOTES}/delta.md": _page("Epsilon", "Named by its title.", type="insight"),
        },
        "external",
    )

    # A value that names a file is a path even when another page carries it as its title.
    by_path = page_names.resolve_page(root, "Notes/alpha.md")
    by_title = page_names.resolve_page(root, "Epsilon")
    by_id = page_names.resolve_page(root, page_names.read_identity(root, by_title).id)

    assert vault_module.title_key("Notes/alpha.md") in find.shared_resolver(root).titles
    assert by_path.removesuffix(".md").endswith("Notes/alpha")
    assert by_title == f"{NOTES}/delta.md"
    assert by_id == by_title


def test_pages_that_share_one_id_are_told_apart_by_their_paths(tmp_path: Path) -> None:
    copied = _page(
        "Copied plan", "Same bytes.", type="insight", exomem_id="0192f0a4-6b7c-4d8e-9f10-a1b2c3d4e5f6"
    )
    root = _materialize(
        tmp_path / "vault",
        {f"{NOTES}/original.md": copied, f"{NOTES}/copy.md": copied},
        "external",
    )

    with pytest.raises(page_names.AmbiguousTitle) as refusal:
        page_names.resolve_page(root, "Copied plan")

    details = refusal.value.details
    assert sorted(row["path"] for row in details["candidates"]) == [
        f"{NOTES}/copy.md",
        f"{NOTES}/original.md",
    ]
    assert details["retry_with"] == {"path": "<path>"}


def test_a_title_key_folds_unicode_form_and_case_but_not_distinct_letters() -> None:
    assert vault_module.title_key("Café Plan ") == vault_module.title_key("CAFÉ plan")
    assert vault_module.title_key("Straße") != vault_module.title_key("Strasse")


def test_raw_material_gives_way_to_an_editable_page_of_the_same_title(tmp_path: Path) -> None:
    root = _materialize(
        tmp_path / "vault",
        {
            f"{NOTES}/plan.md": _page("Rollout plan", "A note.", type="insight"),
            "Knowledge Base/Sources/plan.md": _page("Rollout plan", "Raw capture.", type="source"),
        },
        "external",
    )

    with pytest.raises(page_names.AmbiguousTitle):
        page_names.resolve_page(root, "Rollout plan")

    edit = page_names.resolve_page(root, "Rollout plan", prefer=page_names.prefer_editable)
    assert edit == f"{NOTES}/plan.md"


def test_a_title_shared_with_a_superseded_page_names_the_current_page(build) -> None:
    # A superseded page keeps its title as history; a name that also fits a current page means that page.
    async def run() -> None:
        async with Client(build()) as client:
            current = await _tool(client, "create_note", _new_note("Retry policy"))
            old = await _tool(client, "create_note", _new_note("Retry policy"))
            await _tool(
                client,
                "supersede_note",
                {**_new_note("Retry policy v2"), "note": old["id"], "why": "revise"},
            )

            read = await _tool(client, "read_page", {"page": "Retry policy"})
            assert read.get("error") is None
            assert read["id"] == current["id"]

            # Two current pages with one title still need the caller to choose.
            await _tool(client, "create_note", _new_note("Retry policy"))
            ambiguous = await _tool(client, "read_page", {"page": "Retry policy"})
            assert ambiguous["error"]["code"] == "AMBIGUOUS_REFERENCE"
            assert "2 pages are titled" in ambiguous["error"]["message"]

    asyncio.run(run())


def _titled_page(vault: Path, folder: str, stem: str, title: str) -> str:
    rel = f"Knowledge Base/Notes/{folder}/{stem}.md"
    (vault / rel).write_text(
        f"---\ntitle: {title}\ntype: insight\nstatus: active\n---\n\n# {title}\n\n"
        "## Observations\n\n- [rule] Keep each step small\n",
        encoding="utf-8",
    )
    return rel


_NEW_RULE = {"operation": "add", "category": "rule", "content": "Review each step before it ships"}


def test_an_observation_saved_to_a_file_name_lands_on_the_page_that_holds_it(vault: Path) -> None:
    """Defect: an observation sent to the short name of a page whose title carries a suffix was refused as a missing
    file under the knowledge base root, though one page held that file name."""
    page = _titled_page(vault, "Insights", "Rollout checklist", "Rollout checklist information (16 Dec 2026)")

    saved = commands.op_observe_memory(vault, path="Rollout checklist", **_NEW_RULE)

    assert saved["path"] == page
    assert "Review each step before it ships" in (vault / page).read_text(encoding="utf-8")


_A_NOTE_ID = "6f1c3d52-8f0a-4b8e-9d57-2a0c6a1e4b11"


@pytest.mark.parametrize("reference", [
    "evermatter://queued-write/0123456789abcdef", "exomem://queued-write/0123456789abcdef",
    "evermatter://acquisition/job-1", f"evermatter://memory/{_A_NOTE_ID}#rule-1",
], ids=["queued-save", "queued-save-stored-scheme", "other-namespace", "unit"])
def test_a_reference_that_names_no_note_is_refused_with_the_input_that_names_one(
    vault: Path, reference: str,
) -> None:
    """Defect: a queued save's reference passed as a note was answered NOT_FOUND, "no note has that title or path",
    which told the caller the note was missing instead of that it had passed another kind of reference."""
    for lookup in (
        lambda: page_names.resolve_page(vault, reference),
        lambda: commands.op_observe_memory(vault, path=reference, **_NEW_RULE),
    ):
        with pytest.raises(ValueError) as refused:
            lookup()
        message = str(refused.value)
        assert message.startswith("INVALID_REFERENCE:") and reference in message
        assert "Remediation: Name the note by its reference evermatter://memory/" in message
        assert "its title or its path" in message
    if "queued-write" in reference:
        assert "queued save's reference, not a note" in message
        assert "wait until its receipt says it is applied" in message


def test_a_memory_ref_a_title_and_a_path_still_name_the_note(vault: Path) -> None:
    rel = f"{NOTES}/Insights/rollout-checklist.md"
    (vault / rel).write_text(
        f"---\nevermatter_id: {_A_NOTE_ID}\ntitle: Rollout checklist\ntype: insight\nstatus: active\n---\n\n"
        "# Rollout checklist\n\n## Observations\n\n- [rule] Keep each step small\n",
        encoding="utf-8",
    )
    for name in (f"evermatter://memory/{_A_NOTE_ID}", f"exomem://memory/{_A_NOTE_ID}", "Rollout checklist", rel):
        assert page_names.resolve_page(vault, name).removesuffix(".md").endswith("rollout-checklist"), name
        assert commands.op_observe_memory(vault, path=name, **_NEW_RULE)["path"] == rel, name


def test_an_observation_saved_to_a_file_name_that_two_pages_hold_names_both(vault: Path) -> None:
    first = _titled_page(vault, "Insights", "Rollout checklist", "Rollout checklist information (16 Dec 2026)")
    second = _titled_page(vault, "Patterns", "Rollout checklist", "Rollout checklist pattern")

    with pytest.raises(page_names.AmbiguousTitle) as refusal:
        commands.op_observe_memory(vault, path="Rollout checklist", **_NEW_RULE)

    assert refusal.value.code == "AMBIGUOUS_REFERENCE"
    assert "have the file name" in refusal.value.message
    assert sorted(row["title"] for row in refusal.value.details["candidates"]) == [
        "Rollout checklist information (16 Dec 2026)", "Rollout checklist pattern"]
    assert "Review each step" not in (vault / first).read_text(encoding="utf-8")
    assert "Review each step" not in (vault / second).read_text(encoding="utf-8")


def _typed_surface(*tools: str) -> capabilities.ActiveSurfaceDescriptor:
    return capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=tools, tool_shape="public",
    )


@pytest.mark.parametrize(("listed", "names"), [
    (("search_memory", "read_page"), "search_memory"),
    (("read_page",), "read_page"),
    ((), None),
], ids=["search-listed", "only-read-listed", "none-listed"])
def test_a_missing_page_points_only_at_a_tool_the_surface_lists(listed: tuple[str, ...], names: str | None) -> None:
    """Defect: the NOT_FOUND remediation named `ask_memory` where the serving surface listed no tool for it,
    a tool that an agent on the typed surface cannot call."""
    with capabilities.active_surface(_typed_surface(*listed)):
        remediation = cli_ops.remediation_for("NOT_FOUND")

    assert "ask_memory" not in remediation
    assert (names is None) or f"`{names}`" in remediation


def test_an_observation_of_a_page_that_does_not_exist_says_to_create_it_first(vault: Path) -> None:
    """Defect: the refusal only said to check the path, though an observation never creates its page."""
    with capabilities.active_surface(_typed_surface("search_memory", "create_note")):
        with pytest.raises(ValueError, match="NOT_FOUND") as refused:
            commands.op_observe_memory(vault, path="Gradual rollout checklist", **_NEW_RULE)
        answer = cli_ops.error_dict(refused.value)

    assert "create it first with create_note" in answer["message"]
    assert "search_memory" in answer["message"]
    assert "ask_memory" not in json.dumps(answer)


@pytest.mark.parametrize("style", ["title", "slug"])
@pytest.mark.parametrize("title", [
    "Retry budget", "Q3: revenue / margin", "Ärilogi ja kulud", "検索の再試行", "???", "🚀",
    "sha256 " + "ab12" * 28 + " mismatch",
    "A long working title that goes on well past the cap that every derived file name is cut to, so its end is lost",
])
def test_a_queued_save_counts_for_every_file_name_its_title_can_get(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, style: str, title: str,
) -> None:
    """A check for a missing page skips a queued save only when the page it adds cannot answer to the name. A file
    name that the naming rules give the page, dated or numbered, must count, or a valid save is refused."""
    monkeypatch.setattr(vault_module, "derived_filename_style", lambda *_args, **_kwargs: (style, None))
    stem, _warnings = vault_module.resolve_filename_slug(title, vault_root=tmp_path)
    for name in (title, stem, f"{stem}.md", f"2026-01-02-{stem}", f"{stem}-2", f"{stem} (2)"):
        assert page_names.may_answer_to((title,), name), name
    assert page_names.may_answer_to((title, "chosen-name"), "chosen-name")
    assert not page_names.may_answer_to(("Retry budget",), "Zebra migration ledger")


def test_a_note_named_by_its_bare_id_or_its_id_head_is_read_and_observed(build) -> None:
    """Defect: a note's id passed bare, without its `evermatter://memory/` scheme, or the stable head of its short id
    passed alone, was taken as a file name, so read_page and add_observation answered NOT_FOUND for a note that
    exists. A title spelled like an id that no note holds still names its page."""
    unowned = "0b7e2a9c-3d41-4f6a-8c25-9e1d7f3a6b40"

    async def run() -> None:
        async with Client(build()) as client:
            created = await _tool(client, "create_note", _new_note("Retry policy"))
            ref = (await _tool(client, "read_page", {"page": created["id"]}))["ref"]
            bare = ref.rsplit("/", 1)[1]
            for name in (bare, bare.upper(), created["id"].split(".", 1)[0]):
                read = await _tool(client, "read_page", {"page": name})
                assert read.get("error") is None and "Keep retries bounded" in read["body"], name
                saved = await _tool(client, "add_observation", {
                    "note": name, "category": "rule", "text": f"Review each step before it ships via {name[:7]}",
                })
                assert saved.get("error") is None, saved

            titled = await _tool(client, "create_note", _new_note(unowned))
            read = await _tool(client, "read_page", {"page": unowned})
            assert read.get("error") is None and read["id"] == titled["id"]

    asyncio.run(run())


_SHARED_HEAD = ("0192f0a4-6b7c-4d8e-9f10-a1b2c3d4e5f6", "0192f0a4-6b7c-4d8e-9f10-ffffffffffff")


def test_an_id_head_that_two_visible_pages_share_is_ambiguous_and_a_withheld_page_does_not_count(tmp_path) -> None:
    """Defect: the head of two pages' ids answered NOT_FOUND, as if no page held it."""
    head = page_ids.id_head(_SHARED_HEAD[0], "")
    one, two = (
        _page(title, "Visible.", type="insight", exomem_id=identity)
        for title, identity in zip(("One plan", "Two plan"), _SHARED_HEAD, strict=True)
    )
    both = _materialize(tmp_path / "both" / "vault", {f"{NOTES}/one.md": one, f"{NOTES}/two.md": two}, "external")
    withheld = _materialize(
        tmp_path / "withheld" / "vault", {f"{NOTES}/one.md": one, f"{WITHHELD_DIR}/two.md": two}, "external")

    with request_scope(_principal("external")):
        with pytest.raises(page_names.AmbiguousTitle) as refused:
            page_names.resolve_page(both, head)
        assert page_names.resolve_page(withheld, head) == f"{NOTES}/one.md"

    assert refused.value.code == "AMBIGUOUS_REFERENCE"
    assert refused.value.details["retry_with"] == {"path": page_names.ID_PLACEHOLDER}
    assert {found["title"] for found in refused.value.details["candidates"]} == {"One plan", "Two plan"}


def test_a_title_spelled_like_another_pages_id_names_the_titled_page(tmp_path) -> None:
    """The resolver tries a title before a bare id or the head of one, so no page loses its title to an id."""
    held = _SHARED_HEAD[0]
    head = page_ids.id_head(held, "")
    root = _materialize(tmp_path / "vault", {
        f"{NOTES}/held.md": _page("Held plan", "Held.", type="insight", exomem_id=held),
        f"{NOTES}/bare.md": _page(held, "Titled by an id.", type="insight"),
        f"{NOTES}/head.md": _page(head, "Titled by a head.", type="insight"),
    }, "external")

    with request_scope(_principal("external")):
        assert page_names.resolve_page(root, held) == f"{NOTES}/bare.md"
        assert page_names.resolve_page(root, head) == f"{NOTES}/head.md"
