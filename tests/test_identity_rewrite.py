"""The owner renames every stored `exomem_id` to `evermatter_id` as a job, then rolls it back.

These tests drive the real MCP door over a copy of the fixture vault, as the owner does: preview,
start the previewed plan, then read the job. Notes are written with the keys an earlier release
stored, spelled out literally.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import socket
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from test_maintenance_jobs import (
    _boundary_held,
    _call,
    _preview_job,
    _receipt_entries,
    _session,
    _until,
    _until_terminal,
)
from test_maintenance_jobs import server as maintenance_server  # noqa: F401 - the real door

from evermatter import commands, identity_rewrite, memory_refs, preserve
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.page_journal import PageJournal

NOTES = "Knowledge Base/Notes"
LEGACY, CURRENT = "exomem_id", "evermatter_id"
REWRITE, ROLLBACK = "rewrite-identity", "rollback-identity"


@pytest.fixture
def door(request):
    """The real in-process MCP server over the fixture vault, from the maintenance job tests."""
    return request.getfixturevalue("maintenance_server")


def _write_note(vault: Path, name: str, *identity: str, body: str = "# Page\n") -> str:
    path = vault / NOTES / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = "".join(f"{line}\n" for line in identity)
    head = f"---\ntype: insight\ncreated: 2026-07-09\n{fields}---\n\n"
    path.write_text(head + body, encoding="utf-8")
    return path.relative_to(vault).as_posix()


def _keys(vault: Path, rel: str) -> dict[str, str]:
    """The identity keys a page's frontmatter holds, as stored."""
    frontmatter = vault_module.parse_frontmatter((vault / rel).read_text(encoding="utf-8"))[0]
    return {key: str(value) for key, value in frontmatter.items() if key in (LEGACY, CURRENT)}


def _append(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


class _Vault:
    """Notes that an earlier release wrote, one per way a note can hold its identity."""

    def __init__(self, vault: Path) -> None:
        self.root = vault
        names = ("old", "both", "left", "right", "new", "queried", "late")
        self.ids = {name: memory_refs.new_id() for name in names}
        ids = self.ids
        self.old = _write_note(vault, "old", f"{LEGACY}: {ids['old']}", "title: Old key")
        self.both = _write_note(
            vault, "both", f"{LEGACY}: {ids['both']}", f"{CURRENT}: {ids['both']}"
        )
        self.conflict = _write_note(
            vault, "conflict", f"{LEGACY}: {ids['left']}", f"{CURRENT}: {ids['right']}"
        )
        self.new = _write_note(vault, "new", f"{CURRENT}: {ids['new']}")
        query = f'# Query\n\n```dataview\nTABLE {LEGACY} FROM "Notes"\n```\n'
        self.queried = _write_note(vault, "queried", f"{CURRENT}: {ids['queried']}", body=query)
        self.late = _write_note(vault, "late", f"{LEGACY}: {ids['late']}")
        # A dashboard outside the managed root names the key too; the job lists it and leaves it.
        self.home = "Home.md"
        (vault / self.home).write_text(query, encoding="utf-8")
        # A sidecar of preserved evidence carries an identity like a note, in the key an earlier
        # release wrote.
        saved = preserve.preserve(
            vault,
            scope="Reference",
            category="proof",
            filename="artifact.txt",
            content="evidence",
            description="Evidence sidecar with identity.",
            today=datetime.date(2026, 7, 9),
        )
        self.sidecar = saved.sidecar_path
        sidecar = vault / self.sidecar
        old_spelling = sidecar.read_text(encoding="utf-8").replace(f"{CURRENT}:", f"{LEGACY}:")
        sidecar.write_text(old_spelling, encoding="utf-8")
        self.ids["sidecar"] = _keys(vault, self.sidecar)[LEGACY]
        memory_refs.ReferenceIndex(vault).rebuild_all()

    def snapshot(self) -> dict[str, bytes]:
        pages = (self.root / "Knowledge Base").rglob("*.md")
        return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in pages}

    def assert_every_note_resolves_by_its_original_reference(self) -> None:
        paths = {
            "old": self.old,
            "both": self.both,
            "new": self.new,
            "queried": self.queried,
            "late": self.late,
            "sidecar": self.sidecar,
        }
        for name, rel in paths.items():
            reference = f"exomem://memory/{self.ids[name]}"
            assert memory_refs.resolve_identifier(self.root, reference) == rel, name


async def _listed(client, run_id: str) -> dict[str, dict[str, str | None]]:
    """What a finished job's receipt lists, as `{kind: {path: value}}`."""
    listed: dict[str, dict[str, str | None]] = {}
    for entry in await _receipt_entries(client, run_id):
        listed.setdefault(entry["kind"], {})[entry["path"]] = entry.get("value")
    return listed


async def _preview(client, mode: str) -> tuple[str, dict[str, dict[str, str | None]]]:
    handle, final = await _preview_job(client, {"kind": mode})
    assert final["state"] == "completed", final
    return final["receipt"]["result"]["plan_id"], await _listed(client, handle["run_id"])


async def _start(client, mode: str, plan_id: str) -> dict:
    handle = await _call(
        client,
        "repair_memory",
        {"kind": mode, "dry_run": False, "plan_id": plan_id, "why": "move to the new key"},
    )
    assert handle["state"] == "running", handle
    return handle


async def _preview_then_apply(client, mode: str):
    """The preview's listing, then the finished job of its plan with the receipt it lists."""
    plan_id, preview = await _preview(client, mode)
    final = await _until_terminal(client, (await _start(client, mode, plan_id))["run_id"])
    assert final["state"] == "completed", final
    return preview, final, await _listed(client, final["run_id"])


def test_the_owner_rewrites_a_vault_and_rolls_it_back(door, vault) -> None:
    notes = _Vault(vault)
    original = notes.snapshot()
    ids = notes.ids
    renamed = {notes.old, notes.both, notes.late, notes.sidecar}

    async def preview(client):
        handle, final = await _preview_job(client, {"kind": REWRITE})
        return final, await _listed(client, handle["run_id"])

    final, listed = _session(door, preview)

    # Every machine that shares the vault must read the new key first: the preview says so.
    assert final["receipt"]["notes"]["release_precondition"]
    assert set(listed["planned"]) == renamed
    assert set(listed["body_names_key"]) == {notes.queried, notes.home}
    assert listed["skipped"] == {notes.conflict: "conflicting identity keys"}
    assert notes.snapshot() == original, "a preview writes nothing"

    _, final, receipt = _session(door, lambda client: _preview_then_apply(client, REWRITE))

    assert final["committed"] == 4
    assert set(receipt["committed"]) == renamed
    assert _keys(vault, notes.old) == {CURRENT: ids["old"]}
    assert _keys(vault, notes.sidecar) == {CURRENT: ids["sidecar"]}
    assert _keys(vault, notes.late) == {CURRENT: ids["late"]}
    # Both keys with one value lose the old key. Two values are a conflict the job never settles.
    assert _keys(vault, notes.both) == {CURRENT: ids["both"]}
    assert _keys(vault, notes.conflict) == {LEGACY: ids["left"], CURRENT: ids["right"]}
    assert _keys(vault, notes.new) == {CURRENT: ids["new"]}
    # Only the key's name changed: every other byte of the renamed notes is as it was.
    for rel in (notes.old, notes.late, notes.sidecar):
        legacy_line, current_line = f"{LEGACY}:".encode(), f"{CURRENT}:".encode()
        assert (vault / rel).read_bytes() == original[rel].replace(legacy_line, current_line, 1)
    assert (vault / notes.queried).read_bytes() == original[notes.queried]
    notes.assert_every_note_resolves_by_its_original_reference()

    _, listed = _session(door, lambda client: _preview(client, REWRITE))
    assert "planned" not in listed, "a second run finds nothing left to rename"

    preview, final, receipt = _session(door, lambda client: _preview_then_apply(client, ROLLBACK))

    assert set(preview["planned"]) == renamed
    assert "body_names_key" not in preview, "no note names the key that the rollback leaves"
    assert final["committed"] == 4
    for rel in (notes.old, notes.late, notes.sidecar):
        assert (vault / rel).read_bytes() == original[rel], "a rolled-back note has its old bytes"
    assert _keys(vault, notes.both) == {LEGACY: ids["both"]}
    # A note that no rewrite wrote stays as it was, whichever key it holds.
    assert _keys(vault, notes.new) == {CURRENT: ids["new"]}
    assert _keys(vault, notes.conflict) == {LEGACY: ids["left"], CURRENT: ids["right"]}
    notes.assert_every_note_resolves_by_its_original_reference()


def test_a_note_edited_while_the_rewrite_waits_keeps_its_edit_and_the_next_run_renames_it(
    door, vault
) -> None:
    notes = _Vault(vault)
    edited = vault / notes.old
    edit = "\nAn edit during the wait.\n"

    async def scenario(client):
        plan_id, _ = await _preview(client, REWRITE)
        with _boundary_held(vault):
            handle = await _start(client, REWRITE, plan_id)
            await _until(client, handle["run_id"], lambda s: s.get("phase") == "committing")
            _append(edited, edit)
        final = await _until_terminal(client, handle["run_id"])
        return final, await _listed(client, final["run_id"])

    final, receipt = _session(door, scenario)

    assert final["state"] == "completed"
    assert set(receipt["skipped_changed"]) == {notes.old}
    assert set(receipt["committed"]) == {notes.both, notes.late, notes.sidecar}
    assert _keys(vault, notes.old) == {LEGACY: notes.ids["old"]}
    assert edited.read_text(encoding="utf-8").endswith(edit)

    _, _, receipt = _session(door, lambda client: _preview_then_apply(client, REWRITE))

    assert set(receipt["committed"]) == {notes.old}
    assert _keys(vault, notes.old) == {CURRENT: notes.ids["old"]}
    assert edited.read_text(encoding="utf-8").endswith(edit)


def test_the_rollback_skips_and_lists_a_note_edited_since_the_rewrite(door, vault, monkeypatch) -> None:
    from evermatter import server_runtime

    # Startup can update the sidecar's media state after the rewrite, making it another edited page.
    monkeypatch.setattr(server_runtime, "_start_media_worker", lambda _vault_root, **_kw: None)
    notes = _Vault(vault)
    _session(door, lambda client: _preview_then_apply(client, REWRITE))
    edit = "\nAn edit after the rewrite.\n"
    _append(vault / notes.old, edit)
    (vault / notes.late).unlink()

    preview, final, receipt = _session(door, lambda client: _preview_then_apply(client, ROLLBACK))

    assert set(preview["planned"]) == {notes.both, notes.sidecar}
    assert preview["skipped"] == {
        notes.old: "edited since the rewrite",
        notes.late: identity_rewrite.GONE_SINCE_REWRITE,
    }
    assert set(receipt["committed"]) == {notes.both, notes.sidecar}
    # The edited note keeps its edit and its new key; nothing was copied or lost.
    assert _keys(vault, notes.old) == {CURRENT: notes.ids["old"]}
    assert (vault / notes.old).read_text(encoding="utf-8").endswith(edit)
    assert _keys(vault, notes.sidecar) == {LEGACY: notes.ids["sidecar"]}


def test_a_local_run_rewrites_in_one_call_and_its_rollback_restores_the_notes(vault) -> None:
    notes = _Vault(vault)
    original = notes.snapshot()

    previewed = commands.op_maintain_memory(vault, mode=REWRITE)
    assert previewed["dry_run"] is True and notes.snapshot() == original
    # A plan_id and why belong to a job. Outside one, each refusal names the one local route, so a caller
    # that follows it does not get a second refusal that contradicts the first.
    for arguments in ({"plan_id": "a-plan", "why": "move the key"}, {"why": "move the key"}):
        with pytest.raises(ValueError, match="dry_run=false alone, so leave out plan_id and why"):
            commands.op_maintain_memory(vault, mode=REWRITE, dry_run=False, **arguments)
    assert notes.snapshot() == original

    commands.op_maintain_memory(vault, mode=REWRITE, dry_run=False)
    assert _keys(vault, notes.old) == {CURRENT: notes.ids["old"]}
    assert _keys(vault, notes.both) == {CURRENT: notes.ids["both"]}

    # The record that tells a rollback what it may revert outlives the run, jobs or not.
    commands.op_maintain_memory(vault, mode=ROLLBACK, dry_run=False)
    both_current_line = f"{CURRENT}: {notes.ids['both']}\n".encode()
    assert notes.snapshot() == {
        **original,
        notes.both: original[notes.both].replace(both_current_line, b""),
    }
    notes.assert_every_note_resolves_by_its_original_reference()


def test_a_rollback_without_its_record_lists_the_pages_that_hold_only_the_new_key(
    door, vault
) -> None:
    notes = _Vault(vault)
    _session(door, lambda client: _preview_then_apply(client, REWRITE))
    rewritten = notes.snapshot()
    # The record lives in this machine's state folder: another machine, a moved vault folder or a
    # reset state root has none.
    PageJournal(vault.resolve(), identity_rewrite.RECORD_FILE).path.unlink()

    async def preview(client):
        handle, final = await _preview_job(client, {"kind": ROLLBACK})
        return final, await _listed(client, handle["run_id"])

    final, listed = _session(door, preview)

    result = final["receipt"]["result"]
    new_key_only = {notes.old, notes.both, notes.late, notes.sidecar, notes.new, notes.queried}
    assert result["would_update"] == []
    assert result["not_recorded"] == len(new_key_only)
    assert result["not_recorded_reason"]
    assert set(listed["not_recorded"]) == new_key_only

    _, final, _ = _session(door, lambda client: _preview_then_apply(client, ROLLBACK))

    assert final["committed"] == 0
    assert notes.snapshot() == rewritten, "a rollback never renames a page it has no record of"


def test_a_page_that_the_job_cannot_rename_in_place_is_listed_and_the_job_continues(vault) -> None:
    plain_id, merged_id, half_id = (memory_refs.new_id() for _ in range(3))
    plain = _write_note(vault, "plain", f"{LEGACY}: {plain_id}")
    # The YAML parser reads exomem_id through the merge key, but no entry of the page spells it.
    merged = _write_note(vault, "merged", "base: &b", f"  {LEGACY}: {merged_id}", "<<: *b")
    # Only the new key is empty here, and the listing says which key it is.
    half = _write_note(vault, "half", f"{LEGACY}: {half_id}", f"{CURRENT}:")
    merged_bytes = (vault / merged).read_bytes()

    previewed = commands.op_maintain_memory(vault, mode=REWRITE)

    assert previewed["would_update"] == [plain]
    assert {item["path"]: item["reason"] for item in previewed["skipped"]} == {
        merged: identity_rewrite.NOT_CHANGEABLE_IN_PLACE,
        half: f"empty {CURRENT}",
    }

    commands.op_maintain_memory(vault, mode=REWRITE, dry_run=False)

    assert _keys(vault, plain) == {CURRENT: plain_id}
    assert (vault / merged).read_bytes() == merged_bytes


def test_a_note_moved_after_the_rewrite_is_rolled_back_at_its_new_path(vault) -> None:
    identity = memory_refs.new_id()
    rel = _write_note(vault, "before-the-move", f"{LEGACY}: {identity}")
    commands.op_maintain_memory(vault, mode=REWRITE, dry_run=False)
    moved = vault / NOTES / "Archive" / "after-the-move.md"
    moved.parent.mkdir()
    (vault / rel).rename(moved)
    moved_rel = moved.relative_to(vault).as_posix()

    previewed = commands.op_maintain_memory(vault, mode=ROLLBACK)

    assert previewed["would_update"] == [moved_rel]
    assert previewed["skipped"] == [] and previewed["not_recorded"] == 0

    commands.op_maintain_memory(vault, mode=ROLLBACK, dry_run=False)

    assert _keys(vault, moved_rel) == {LEGACY: identity}


@pytest.mark.parametrize("flag", ["EVERMATTER_HOSTED_CELL", "EVERMATTER_CLOUD_CELL"])
def test_a_cloud_vault_previews_and_rolls_back_but_does_not_start_the_rewrite(
    vault, monkeypatch, flag
) -> None:
    identity = memory_refs.new_id()
    rel = _write_note(vault, "cloud-note", f"{LEGACY}: {identity}")
    original = (vault / rel).read_bytes()
    monkeypatch.setenv(flag, "1")

    previewed = commands.op_maintain_memory(vault, mode=REWRITE)
    assert previewed["would_update"] == [rel]
    assert previewed["diagnostics"]["start_refused"] == identity_rewrite.CLOUD_START_REFUSED
    with pytest.raises(OpError) as refused:
        commands.op_maintain_memory(vault, mode=REWRITE, dry_run=False)
    assert refused.value.code == "IDENTITY_REWRITE_OPERATOR_ONLY"
    assert "Do not retry" in refused.value.remediation
    assert (vault / rel).read_bytes() == original
    assert commands.op_maintain_memory(vault, mode=ROLLBACK, dry_run=False)["updated"] == []


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Cloud uses Linux peer credentials")
def test_cell_local_control_starts_only_the_reviewed_plan_for_its_writable_cell(door, vault, monkeypatch) -> None:
    from evermatter import media_brakes
    from evermatter.cloud_identity_operator import _address, identity_rewrite_listener

    cell_id = "a" * 16
    identity = memory_refs.new_id()
    rel = _write_note(vault, "cloud-note", f"{LEGACY}: {identity}")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", cell_id)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "test-cell-bearer-" + "x" * 32)
    # This host has no Cloud cell cgroup. Exercise the job with the cell's normal memory budget available.
    monkeypatch.setattr(media_brakes, "pressure_exceeded", lambda *_: False)

    @asynccontextmanager
    async def serving(_server):
        yield

    async def request(operation: str, *, target: str = cell_id, serving_cell: str = cell_id, **kwargs):
        reader, writer = await asyncio.open_unix_connection(_address(serving_cell))
        try:
            writer.write(json.dumps({"operation": operation, "cell_id": target, **kwargs}).encode() + b"\n")
            await writer.drain()
            return json.loads(await asyncio.wait_for(reader.readline(), timeout=6))
        finally:
            writer.close()
            await writer.wait_closed()

    async def terminal(handle):
        async with asyncio.timeout(30):
            while True:
                result = await request("status", run_id=handle["run_id"])
                if result["state"] != "running":
                    assert "committed" not in result
                    return await request("status", run_id=handle["run_id"], receipt=True)
                await asyncio.sleep(0.05)

    async def scenario(client):
        async with identity_rewrite_listener(serving, vault, cell_id)(door):
            wrong_cell = await request("preview", target="b" * 16, mode=REWRITE)
            assert wrong_cell == {"error": "WRONG_CELL"}

            plan = identity_rewrite._plan
            planning, release = threading.Event(), threading.Event()

            def slow_plan(*args):
                planning.set()
                assert release.wait(10)
                return plan(*args)

            with monkeypatch.context() as paused:
                paused.setattr(identity_rewrite, "_plan", slow_plan)
                public = await _call(client, "check_memory", {"kind": REWRITE})
                try:
                    assert await asyncio.to_thread(planning.wait, 6), public
                    assert await request("preview", mode=REWRITE) == {"error": "MAINTENANCE_JOB_ACTIVE"}
                finally:
                    release.set()
                assert (await _until_terminal(client, public["run_id"]))["state"] == "completed"
            assert await request("status", run_id=public["run_id"]) == {"error": "NOT_FOUND"}

            unreadable = vault / "Dashboard.md"
            unreadable.write_bytes(b"\xff")
            unreadable_governed = vault / NOTES / "Damaged.md"
            unreadable_governed.write_bytes(b"\xff")
            inaccessible = vault / "Unavailable"
            inaccessible.mkdir()
            iterdir, scandir = Path.iterdir, os.scandir

            def restricted_iterdir(path):
                if path == inaccessible:
                    raise PermissionError(path)
                return iterdir(path)

            def restricted_scandir(path="."):
                if str(path) == str(inaccessible):
                    raise PermissionError(path)
                return scandir(path)

            # A folder that cannot be read refuses every way to list it; the vault walk lists with `os.scandir`.
            with monkeypatch.context() as partial_scan:
                partial_scan.setattr(Path, "iterdir", restricted_iterdir)
                partial_scan.setattr(os, "scandir", restricted_scandir)
                first = await terminal(await request("preview", mode=REWRITE))
            assert first["state"] == "completed" and first["planned"] == 1, first
            assert first["skipped"] == 1
            assert first["mode"] == REWRITE and first["preview"] is True
            assert first["body_scan_unreadable"] == 3
            unreadable.unlink()
            unreadable_governed.unlink()
            # A restored job store may contain a good preview from the original cell.
            other_cell = "b" * 16
            with monkeypatch.context() as restored_cell:
                restored_cell.setenv("EVERMATTER_CLOUD_CELL_ID", other_cell)
                async with identity_rewrite_listener(serving, vault, other_cell)(door):
                    target = {"target": other_cell, "serving_cell": other_cell, "run_id": first["run_id"]}
                    assert await request("status", **target) == {"error": "NOT_FOUND"}
                    assert await request("start", **target, mode=REWRITE, why="complete the reviewed rename") == {
                        "error": "NOT_FOUND",
                    }
            refused = await request("start", mode=ROLLBACK, run_id=first["run_id"], why="complete the reviewed rename")
            assert refused == {"error": "MAINTENANCE_MODE_MISMATCH"}
            monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")
            refused = await request("start", mode=REWRITE, run_id=first["run_id"], why="complete the reviewed rename")
            assert refused == {"error": "VAULT_READ_ONLY"}
            monkeypatch.delenv("EVERMATTER_CLOUD_READ_ONLY")

            _append(vault / rel, "\nAn edit after preview.\n")
            original = (vault / rel).read_bytes()
            stale = await terminal(await request(
                "start", mode=REWRITE, run_id=first["run_id"], why="complete the reviewed rename",
            ))
            assert stale["error_code"] == "STALE_MAINTENANCE_PLAN"
            assert stale["committed"] == stale["outcome_unknown"] == 0
            assert (vault / rel).read_bytes() == original

            preview = await terminal(await request("preview", mode=REWRITE))
            other_preview = await terminal(await request("preview", mode=REWRITE))
            approved = {"mode": REWRITE, "run_id": preview["run_id"], "why": "complete the reviewed rename"}
            inspected = await _call(client, "check_memory", {"kind": "maintenance-job", "run_id": preview["run_id"]})
            with _boundary_held(vault):
                started = await request("start", **approved)
                assert await request("start", **{**approved, "run_id": other_preview["run_id"]}) == {
                    "error": "MAINTENANCE_JOB_ACTIVE",
                }
                refused = await _call(client, "repair_memory", {
                    "kind": REWRITE, "dry_run": False, "why": approved["why"],
                    "plan_id": inspected["receipt"]["result"]["plan_id"],
                })
                assert refused["error"]["code"] == "IDENTITY_REWRITE_OPERATOR_ONLY", refused
            written = await terminal(started)
            assert written["state"] == "completed" and written["committed"] == 1
            assert written["skipped_changed"] == written["outcome_unknown"] == 0
            assert written["preview"] is False
            monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")
            retried = await request("start", **approved)
            assert retried == {"run_id": written["run_id"], "state": "completed", "started": False}
            monkeypatch.delenv("EVERMATTER_CLOUD_READ_ONLY")
            assert _keys(vault, rel) == {CURRENT: identity}

            journal_path = PageJournal(vault.resolve(), identity_rewrite.RECORD_FILE).path
            record = journal_path.read_bytes()
            journal_path.unlink()
            without_record = await terminal(await request("preview", mode=ROLLBACK))
            assert without_record["planned"] == 0 and without_record["not_recorded"] >= 1
            journal_path.write_bytes(record)
            undo = await terminal(await request("preview", mode=ROLLBACK))
            restored = await terminal(await request(
                "start", mode=ROLLBACK, run_id=undo["run_id"], why="undo the reviewed rename",
            ))
            assert restored["state"] == "completed" and restored["committed"] == 1
            assert (vault / rel).read_bytes() == original

    _session(door, scenario)


def test_notes_that_share_an_id_are_listed_and_neither_job_changes_them(vault) -> None:
    shared_id, copied_id, solo_id = (memory_refs.new_id() for _ in range(3))
    first = _write_note(vault, "twin-a", f"{LEGACY}: {shared_id}", body="# One\n")
    second = _write_note(vault, "twin-b", f"{LEGACY}: {shared_id}", body="# Two\n")
    copied = _write_note(vault, "copied", f"{LEGACY}: {copied_id}")
    solo = _write_note(vault, "solo", f"{LEGACY}: {solo_id}")
    twins = {first: (vault / first).read_bytes(), second: (vault / second).read_bytes()}
    duplicate = {first: identity_rewrite.DUPLICATE_ID, second: identity_rewrite.DUPLICATE_ID}

    previewed = commands.op_maintain_memory(vault, mode=REWRITE)

    assert sorted(previewed["would_update"]) == sorted([copied, solo])
    assert {item["path"]: item["reason"] for item in previewed["skipped"]} == duplicate

    commands.op_maintain_memory(vault, mode=REWRITE, dry_run=False)

    assert {rel: (vault / rel).read_bytes() for rel in twins} == twins
    assert _keys(vault, solo) == {CURRENT: solo_id}

    # A note copied in the editor after the rewrite shares its id with the note the rewrite wrote.
    copy = _write_note(vault, "copied-copy", f"{CURRENT}: {copied_id}")
    both = {copied: (vault / copied).read_bytes(), copy: (vault / copy).read_bytes()}

    previewed = commands.op_maintain_memory(vault, mode=ROLLBACK)

    assert previewed["would_update"] == [solo]
    assert {item["path"]: item["reason"] for item in previewed["skipped"]} == {
        **duplicate,
        copied: identity_rewrite.DUPLICATE_ID,
        copy: identity_rewrite.DUPLICATE_ID,
    }
    assert previewed["not_recorded"] == 0

    commands.op_maintain_memory(vault, mode=ROLLBACK, dry_run=False)

    assert {rel: (vault / rel).read_bytes() for rel in both} == both
    assert _keys(vault, solo) == {LEGACY: solo_id}
