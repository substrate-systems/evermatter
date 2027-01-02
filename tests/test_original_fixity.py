"""Stored originals are verified in the background, restored only from a matching copy, and reported.

Each test runs the real walk and pass on a temporary vault and injects the damage on disk.
The data is invented.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import sqlite3
import threading
import zipfile
from pathlib import Path

import pytest
from test_media_store import _offload
from test_media_store import selected_store as selected_store

from evermatter import (
    adopt,
    archive_members,
    attention,
    commands,
    foreground_priority,
    lexstore,
    local_import,
    media_store,
    original_fixity,
    preserve,
    reserved_paths,
    runtime_readiness,
)
from evermatter.governance.principal import library_scope
from evermatter.vault_store import relationship_files

TRANSCRIPT = b"Field recording, side A: the river gauge read 2.4 m at dawn.\n"
DAMAGED = b"Field recording, side A: the river gauge read 9.9 m at dawn.\n"  # same size, other bytes


@pytest.fixture(autouse=True)
def _fixity_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
    # Local import journals live in the user's state folder; a test reads only its own.
    monkeypatch.setattr("evermatter.machine_paths.journal_home", lambda name: tmp_path / "user-state")


def _stored(vault: Path, category: str, data: bytes = TRANSCRIPT) -> Path:
    with library_scope():
        captured = preserve.preserve(vault, scope="Field", category=category, filename="side-a.txt",
                                     content=data.decode())
    return vault / captured.path


def _member_blob(vault: Path, data: bytes = TRANSCRIPT) -> Path:
    """Preserve an archive kept as members whose one member holds `data`; return its pool blob."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("export/side-a.txt", data)
    archive_members.preserve_members(
        vault, guard=contextlib.nullcontext, scope="Device", category="Exports", filename="export.zip",
        stream=io.BytesIO(buffer.getvalue()), max_bytes=1024 * 1024, verified="upload",
    )
    family = vault / "Knowledge Base" / "Evidence" / "Device" / "Exports"
    return next(family.rglob(f"{hashlib.sha256(data).hexdigest()}.gz"))


def _text_source(vault: Path) -> Path:
    """Write an imported text Source page that fences its original; return the page."""
    text = "Meeting notes from the gauge survey.\nThe river rose overnight.\n"
    data = text.encode()
    planned = {"title": "Gauge survey", "original_path": "Notes/gauge-survey.md",
               "original_sha256": hashlib.sha256(data).hexdigest(), "original_bytes": len(data)}
    page = vault / "Knowledge Base" / "Sources" / "Gauge survey.md"
    page.write_text(adopt.render_text_source(planned, text, date_iso="2026-11-01", collection=None))
    return page


def _trash(vault: Path) -> dict[str, bytes]:
    root = vault / "Knowledge Base" / "_trash"
    return {path.name: path.read_bytes() for path in root.rglob("*") if path.is_file()} if root.is_dir() else {}


def _findings(vault: Path) -> list:
    findings, coverage = original_fixity.attention_findings(vault)
    assert coverage is None
    return findings


def test_audit_reports_unknown_fixity_count_when_the_next_pass_stops(vault, monkeypatch):
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}
    assert commands.op_audit(vault, categories=["original_fixity"])["meta"]["coverage"]["checks"] == {
        "original_fixity": {"status": "complete", "count": 0},
    }
    original.unlink()
    stop = threading.Event()

    def cancel_before_inspection(*args, **kwargs):
        stop.set()
        foreground_priority.check_cancelled()

    with monkeypatch.context() as patched:
        patched.setattr(original_fixity, "_stat", cancel_before_inspection)
        with pytest.raises(foreground_priority.BulkCancelled), foreground_priority.bulk(stop=stop):
            original_fixity.run_pass(vault)

    assert original_fixity.status(vault)["coverage"] == "partial"
    report = commands.op_audit(vault, categories=["original_fixity"])
    assert report["meta"]["coverage"]["checks"] == {"original_fixity": {"status": "partial", "count": None}}
    assert report["presentation"]["actionable_count"] is None
    assert original_fixity.run_pass(vault).outcomes == {"missing": 1}
    assert commands.op_audit(vault, categories=["original_fixity"])["meta"]["coverage"]["checks"] == {
        "original_fixity": {"status": "complete", "count": 1},
    }


def test_audit_reports_unknown_fixity_count_while_an_original_was_never_read(vault):
    _stored(vault, "Recordings")
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault, budget=1).outcomes == {}  # out of allowance before it reads the original

    report = commands.op_audit(vault, categories=["original_fixity"])
    assert report["meta"]["coverage"]["checks"] == {"original_fixity": {"status": "partial", "count": None}}


def test_audit_reports_unknown_fixity_count_when_a_pass_cannot_inspect_an_original(vault):
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}
    original.unlink()
    original.mkdir()
    assert original_fixity.run_pass(vault).unreadable == 1

    report = commands.op_audit(vault, categories=["original_fixity"])
    assert report["meta"]["coverage"]["checks"] == {"original_fixity": {"status": "partial", "count": None}}


def test_a_pass_restores_a_damaged_original_from_a_matching_copy_and_keeps_the_changed_bytes_in_trash(
    vault: Path,
) -> None:
    original = _stored(vault, "Recordings")
    _member_blob(vault)  # an archive member with the same bytes: the copy the restore uses
    original_fixity.walk(vault)
    # The original, the archive's manifest (a stored original itself) and the member's pool blob.
    assert original_fixity.run_pass(vault).outcomes == {"verified": 3}

    original.write_bytes(DAMAGED)
    result = original_fixity.run_pass(vault, budget=0)  # no re-hash budget: only the changed file is read

    assert result.outcomes == {"restored": 1}
    assert original.read_bytes() == TRANSCRIPT
    trashed = _trash(vault)
    payload = next(name for name in trashed if not name.endswith(".meta.json"))
    assert trashed[payload] == DAMAGED
    metadata = json.loads(trashed[payload + ".meta.json"])
    assert metadata["original_path"] == original.relative_to(vault).as_posix()
    assert (metadata["reason"], metadata["cause"]) == ("original_fixity", "edited")
    assert metadata["expected_sha256"] == hashlib.sha256(TRANSCRIPT).hexdigest()
    assert metadata["found_sha256"] == hashlib.sha256(DAMAGED).hexdigest()
    [finding] = _findings(vault)
    assert (finding.severity, finding.meta["state"]) == ("info", "restored")
    assert [copy["source"] for copy in finding.meta["route"]] == ["pool_blob"]
    # A restore needs no operator: Cloud readiness counts only what still needs the owner.
    assert original_fixity.readiness(vault) == {"state": "measured", "unresolved": 0}


def test_a_damaged_pool_blob_is_restored_from_a_stored_original_as_the_same_blob(vault: Path) -> None:
    blob = _member_blob(vault)
    _stored(vault, "Recordings")
    before = blob.read_bytes()
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    blob.write_bytes(gzip.compress(DAMAGED))
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    # Equal members give equal blobs, so the restore writes back exactly the bytes the import wrote.
    assert blob.read_bytes() == before


def test_a_local_import_s_outside_file_restores_a_damaged_original(vault: Path, tmp_path: Path) -> None:
    folder = tmp_path / "Field disk"
    folder.mkdir()
    (folder / "side-a.txt").write_bytes(TRANSCRIPT)
    assert local_import.stage(folder, vault)["ok"]
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.write_bytes(DAMAGED)
    assert original_fixity.run_pass(vault).outcomes == {"restored": 1}

    assert original.read_bytes() == TRANSCRIPT
    [finding] = _findings(vault)
    assert finding.meta["route"] == [{"source": "local_import", "path": str(folder / "side-a.txt")}]


def test_damage_without_a_matching_copy_changes_nothing_and_asks_the_owner(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.write_bytes(DAMAGED)
    assert original_fixity.run_pass(vault).outcomes == {"corrupt_no_copy": 1}

    assert original.read_bytes() == DAMAGED
    assert _trash(vault) == {}
    [finding] = _findings(vault)
    assert (finding.severity, finding.meta["state"], finding.meta["route"]) == ("error", "corrupt_no_copy", [])
    assert "restore it from a backup" in finding.proposed_fix and "cell-original-offer" not in finding.proposed_fix
    # The owner sees it without naming the category.
    assert attention.attention(vault, record_surfacing=False).summary.get("original_fixity") == 1
    assert original_fixity.readiness(vault) == {"state": "measured", "unresolved": 1}


def test_a_deleted_original_is_reported_with_its_copies_and_never_restored(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    spare = _stored(vault, "Spares")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.unlink()
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    assert not original.exists()  # the deletion may be deliberate
    [finding] = _findings(vault)
    assert finding.meta["route"] == [{"source": "stored_original", "path": spare.relative_to(vault).as_posix()}]
    assert "restore it from a backup" in finding.proposed_fix  # a step that every install can take
    assert "support's offer or a failed repair" in finding.proposed_fix  # both sources of a kept copy
    assert "cell-original-offer" not in finding.proposed_fix  # an internal command is no advice for an owner
    assert original_fixity.readiness(vault) == {"state": "measured", "unresolved": 1}


def _offer(vault: Path, data: bytes = TRANSCRIPT) -> Path:
    """What an operator's offer leaves in private state: the original's plaintext, named by its digest."""
    kept = original_fixity.kept_path(vault, hashlib.sha256(data).hexdigest())
    kept.write_bytes(data)
    return kept


def _files(vault: Path) -> dict[str, bytes]:
    return {path.relative_to(vault).as_posix(): path.read_bytes() for path in vault.rglob("*") if path.is_file()}


def test_a_deleted_original_is_restored_from_a_kept_copy_outside_the_budget(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}
    kept = _offer(vault)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    assert original.read_bytes() == TRANSCRIPT
    assert not kept.exists()  # no row needs it any more: the sweep removes it
    [finding] = _findings(vault)
    assert (finding.severity, [step["source"] for step in finding.meta["route"]]) == ("info", ["kept_copy"])
    assert original_fixity.readiness(vault) == {"state": "measured", "unresolved": 0}
    assert original_fixity.run_pass(vault, budget=0).outcomes == {}


def test_a_kept_copy_that_cannot_be_staged_for_want_of_space_is_named_in_the_route_and_tried_again(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import errno

    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}
    kept = _offer(vault)
    copy_parts = original_fixity._copy_parts

    def full_disk(*args, **kwargs):
        raise OSError(errno.ENOSPC, "no space left on device")

    monkeypatch.setattr(original_fixity, "_copy_parts", full_disk)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    assert not original.exists() and kept.exists()
    [finding] = _findings(vault)
    assert {"source": "kept_copy", "failed": "OSError"} in finding.meta["route"]  # the runbook reads the code here
    assert all("refused" not in step for step in finding.meta["route"])
    monkeypatch.setattr(original_fixity, "_copy_parts", copy_parts)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}
    assert original.read_bytes() == TRANSCRIPT


def test_a_kept_copy_that_goes_away_while_it_is_staged_leaves_no_failed_entry(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale failed code would send the operator to the volume's free space instead of a new offer."""
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    original_fixity.run_pass(vault, budget=0)
    kept = _offer(vault)

    def copy_gone(*args, **kwargs):
        kept.unlink()
        raise FileNotFoundError(kept)

    monkeypatch.setattr(original_fixity, "_copy_parts", copy_gone)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    [finding] = _findings(vault)
    assert all(step.get("source") != "kept_copy" for step in finding.meta["route"])


def test_a_failed_kept_copy_entry_goes_when_someone_deletes_the_copy_between_passes(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale failed entry says the next check tries a copy that is gone, instead of asking for a new offer."""
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    original_fixity.run_pass(vault, budget=0)
    kept = _offer(vault)

    def unreadable(*args, **kwargs):
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patched:
        patched.setattr(original_fixity, "_copy_parts", unreadable)
        original_fixity.run_pass(vault, budget=0)
    [finding] = _findings(vault)
    assert [step for step in finding.meta["route"] if step.get("source") == "kept_copy" and "failed" in step]

    kept.unlink()
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    [finding] = _findings(vault)
    assert all(step.get("source") != "kept_copy" for step in finding.meta["route"])


def test_two_deleted_originals_of_one_digest_both_come_back_from_one_kept_copy(vault: Path) -> None:
    """The sweep must not drop the copy after the first row: it serves every unresolved row of its digest."""
    first = _stored(vault, "Recordings")
    second = _stored(vault, "Spares")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    first.unlink()
    second.unlink()
    _offer(vault)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 2}

    assert (first.read_bytes(), second.read_bytes()) == (TRANSCRIPT, TRANSCRIPT)


@pytest.mark.parametrize(("fault", "code"), [("wrong_bytes", "hash_mismatch"), ("link", "not_regular")])
def test_a_kept_copy_that_is_a_link_or_hashes_to_other_bytes_writes_nothing_until_a_new_offer(
        vault: Path, tmp_path: Path, fault: str, code: str) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    original_fixity.run_pass(vault, budget=0)
    kept = original_fixity.kept_path(vault, hashlib.sha256(TRANSCRIPT).hexdigest())
    if fault == "link":
        outside = tmp_path / "outside.txt"
        outside.write_bytes(TRANSCRIPT)
        kept.symlink_to(outside)
    else:
        kept.write_bytes(DAMAGED)
    before = _files(vault)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    assert _files(vault) == before and not original.exists()
    [finding] = _findings(vault)
    assert [step["refused"] for step in finding.meta["route"] if step["source"] == "kept_copy"] == [code]
    assert not os.path.lexists(kept)  # every row of the digest refused it: the sweep removes it
    original_fixity.run_pass(vault, budget=0)
    [finding] = _findings(vault)
    # The refusal outlives its copy: without it the operator's runbook would say to repeat the same offer.
    assert [step["refused"] for step in finding.meta["route"] if step["source"] == "kept_copy"] == [code]

    _offer(vault)  # a new offer is a new file, which fixity tries again

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}
    assert original.read_bytes() == TRANSCRIPT


def test_a_file_that_appears_at_a_missing_original_s_path_before_the_restore_is_never_replaced(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    beside = [path.name for path in original.parent.iterdir()]
    _offer(vault)
    stage = original_fixity._stage

    def stage_then_reuse(*args, **kwargs):
        staged = stage(*args, **kwargs)
        original.write_bytes(b"The owner's new file.\n")  # between the check and the placement
        return staged

    monkeypatch.setattr(original_fixity, "_stage", stage_then_reuse)

    result = original_fixity.run_pass(vault, budget=0)

    assert (result.outcomes, result.rescheduled) == ({"missing": 1}, 1)
    assert original.read_bytes() == b"The owner's new file.\n"
    assert sorted(path.name for path in original.parent.iterdir()) == sorted([*beside, original.name])  # no leftover


def test_a_missing_original_whose_companion_was_retired_refuses_the_kept_copy_and_writes_nothing(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A retired companion files nothing: bytes written at its path would revive a deletion."""
    from evermatter import trash_metadata

    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    monkeypatch.setattr(trash_metadata, "retired_companion", lambda *args, **kwargs: True)  # its verdict is tested there
    kept = _offer(vault)
    staged: list[str] = []
    stage = original_fixity._stage
    monkeypatch.setattr(original_fixity, "_stage", lambda *args, **kwargs: staged.append("stage") or stage(*args, **kwargs))

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    [finding] = _findings(vault)
    [refusal] = [step for step in finding.meta["route"] if step["source"] == "kept_copy"]
    assert refusal["refused"] == "companion_retired" and not original.exists()
    assert not kept.exists()  # every row of the digest refused it
    # A new offer is a new file: it is tried again, and refused again.
    os.utime(_offer(vault), ns=(1, 1))
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}
    [finding] = _findings(vault)
    [again] = [step for step in finding.meta["route"] if step["source"] == "kept_copy"]
    assert (again["refused"], again["kept"] != refusal["kept"]) == ("companion_retired", True)
    assert staged == [] and not original.exists()


def test_a_deleted_member_blob_is_restored_compressed_from_a_kept_copy_of_its_bytes(vault: Path) -> None:
    blob = _member_blob(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    blob.unlink()
    _offer(vault)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    assert gzip.decompress(blob.read_bytes()) == TRANSCRIPT  # the member's own encoding, not the plaintext


def test_a_damaged_member_blob_is_repaired_once_from_a_kept_copy_in_its_compressed_form(vault: Path) -> None:
    blob = _member_blob(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    damaged = gzip.compress(DAMAGED)
    blob.write_bytes(damaged)
    _offer(vault)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    assert gzip.decompress(blob.read_bytes()) == TRANSCRIPT
    assert [data for name, data in _trash(vault).items() if not name.endswith(".meta.json")] == [damaged]
    assert original_fixity.run_pass(vault, budget=0).outcomes == {}
    assert len(_trash(vault)) == 2  # the payload and its metadata, once


def test_a_restore_that_does_not_read_back_is_not_recorded_and_is_not_tried_again_from_that_copy(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    original.unlink()
    kept = _offer(vault)
    rename = original_fixity._rename

    def rename_then_lose_the_bytes(filesystem, parent, name, written, destination, leaf, **kwargs):
        rename(filesystem, parent, name, written, destination, leaf, **kwargs)
        if leaf == original.name:
            original.write_bytes(DAMAGED)  # the medium did not keep what was written

    monkeypatch.setattr(original_fixity, "_rename", rename_then_lose_the_bytes)
    monkeypatch.setattr(original_fixity, "_drop_unneeded_kept_copies", lambda *args: None)

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"missing": 1}

    [finding] = _findings(vault)
    assert [step["refused"] for step in finding.meta["route"]] == ["read_back_failed"]
    staged: list[str] = []
    stage = original_fixity._stage
    monkeypatch.setattr(original_fixity, "_stage", lambda vault, row, copy, *a, **k: staged.append(copy["source"])
                        or stage(vault, row, copy, *a, **k))

    original_fixity.run_pass(vault, budget=0)

    assert "kept_copy" not in staged and kept.exists()


def test_the_restorable_index_replaces_the_old_one_without_rebuilding_the_table(vault: Path) -> None:
    """A schema version change would wipe the table and re-hash every original in every cell."""
    digest = hashlib.sha256(b"kept").hexdigest()
    with contextlib.closing(original_fixity._connect(vault)) as connection, connection:
        connection.execute("INSERT INTO originals(path, sha256, kind, binding, state) VALUES ('a.txt', ?, 'file', "
                           "'a.txt.md', ?)", (digest, original_fixity.VERIFIED))
        connection.execute("CREATE INDEX IF NOT EXISTS originals_unresolved ON originals(sha256) "
                           "WHERE state = 'corrupt_no_copy'")

    with contextlib.closing(original_fixity._connect(vault)) as connection:
        indexes = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        rows = connection.execute("SELECT path, state FROM originals").fetchall()

    assert "originals_restorable" in indexes and "originals_unresolved" not in indexes
    assert rows == [("a.txt", original_fixity.VERIFIED)]


def test_an_evicted_original_is_never_downloaded(vault: Path, selected_store, monkeypatch) -> None:
    original = _stored(vault, "Recordings")
    _offload(vault, original)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    assert media_store.evict(vault, original)
    opened: list[Path] = []
    real_store_for = media_store.store_for
    # Every read of the store, a download included, starts by opening it.
    monkeypatch.setattr(media_store, "store_for", lambda vault, name=None: (opened.append(vault), real_store_for(vault, name))[1])

    assert original_fixity.run_pass(vault).outcomes == {"evicted": 1}
    assert original_fixity.run_pass(vault).outcomes == {"evicted": 1}

    assert opened == []
    assert not original.exists()
    assert _findings(vault) == []


def test_a_pass_rehashes_unchanged_originals_only_within_its_budget_oldest_first(vault: Path) -> None:
    for category in ("North", "South", "East"):
        _stored(vault, category, TRANSCRIPT.replace(b"side A", category.encode().ljust(6)))
    original_fixity.walk(vault)

    def verified_at() -> dict[str, float | None]:
        with contextlib.closing(sqlite3.connect(original_fixity.table_path(vault))) as table:
            return dict(table.execute("SELECT path, verified_at FROM originals"))

    first = original_fixity.run_pass(vault, budget=2 * len(TRANSCRIPT))
    after_first = verified_at()
    second = original_fixity.run_pass(vault, budget=2 * len(TRANSCRIPT))
    after_second = verified_at()

    assert (first.rehashed_bytes, first.outcomes) == (2 * len(TRANSCRIPT), {"verified": 2})
    assert (second.rehashed_bytes, second.outcomes) == (2 * len(TRANSCRIPT), {"verified": 2})
    # The original the first pass left unverified goes first, then the oldest verification.
    [left] = [path for path, when in after_first.items() if when is None]
    oldest, newest = sorted((path for path in after_first if path != left), key=lambda path: after_first[path])
    assert after_second[newest] == after_first[newest]
    assert after_second[left] is not None and after_second[oldest] > after_first[oldest]


def test_a_changed_original_is_hashed_even_when_the_budget_is_spent(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.write_bytes(DAMAGED)
    result = original_fixity.run_pass(vault, budget=0)

    assert (result.rehashed_bytes, result.changed_bytes) == (0, len(DAMAGED))
    assert result.outcomes == {"corrupt_no_copy": 1}


def test_an_original_larger_than_one_budget_is_verified_by_a_later_pass(vault: Path) -> None:
    _stored(vault, "Recordings")
    original_fixity.walk(vault)
    half = len(TRANSCRIPT) // 2 + 1

    assert original_fixity.run_pass(vault, budget=half).outcomes == {}
    assert original_fixity.run_pass(vault, budget=half).outcomes == {"verified": 1}


@pytest.mark.parametrize("cause", ["edited", "corrupted"])
def test_an_edit_and_storage_damage_are_told_apart_and_both_restored(vault: Path, cause: str) -> None:
    original = _stored(vault, "Recordings")
    _member_blob(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.write_bytes(DAMAGED)
    if cause == "corrupted":
        # Storage damage leaves the stat as it was; recording the stat the file has now stands in for it.
        info = os.lstat(original)
        record = {"inode": info.st_ino, "size": info.st_size, "mtime_ns": info.st_mtime_ns,
                  "ctime_ns": info.st_ctime_ns}
        with contextlib.closing(sqlite3.connect(original_fixity.table_path(vault))) as table, table:
            table.execute("UPDATE originals SET identity = ?", (json.dumps(record),))
    original_fixity.run_pass(vault)

    [finding] = _findings(vault)
    assert (finding.meta["state"], finding.meta["cause"]) == ("restored", cause)
    assert original.read_bytes() == TRANSCRIPT


def test_a_write_during_a_restore_is_kept_and_the_restore_is_left_to_the_next_pass(vault: Path, monkeypatch) -> None:
    original = _stored(vault, "Recordings")
    _stored(vault, "Spares")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    racing = b"Field recording, side A: corrected by hand while the pass ran.\n"
    real_stage = original_fixity._stage

    def stage_then_write(*args, **kwargs):
        staged = real_stage(*args, **kwargs)
        original.write_bytes(racing)
        return staged

    monkeypatch.setattr(original_fixity, "_stage", stage_then_write)
    original.write_bytes(DAMAGED)
    result = original_fixity.run_pass(vault)

    assert (result.rescheduled, result.outcomes) == (1, {"verified": 1})
    assert original.read_bytes() == racing
    assert _trash(vault) == {}


def test_the_changed_bytes_of_a_raw_protected_original_keep_their_protection_in_trash(vault: Path) -> None:
    with library_scope():
        captured = [preserve.preserve(vault, scope="Field", category=category, filename="side-a.txt",
                                      content=TRANSCRIPT.decode(), raw_protection=True)
                    for category in ("Recordings", "Spares")]
    original = vault / captured[0].path
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.write_bytes(DAMAGED)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    payload = next(name for name in _trash(vault) if not name.endswith(".meta.json"))
    assert payload.startswith("__exomem_raw_v1__")


def test_a_damaged_text_original_is_reported_and_its_source_page_is_never_written(vault: Path) -> None:
    page = _text_source(vault)
    # A file with the same bytes, which must never overwrite the page.
    _stored(vault, "Notes", b"Meeting notes from the gauge survey.\nThe river rose overnight.\n")
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault).outcomes == {"verified": 2}

    damaged = page.read_bytes().replace(b"rose overnight", b"fell overnight")
    page.write_bytes(damaged)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"corrupt_no_copy": 1}

    assert page.read_bytes() == damaged
    [finding] = _findings(vault)
    assert finding.meta["cause"] == "edited"
    assert finding.meta["route"] == [{"source": "import_again", "path": "Notes/gauge-survey.md"}]


def test_a_line_added_after_a_text_original_s_fence_stays_reported_across_the_next_walk(vault: Path) -> None:
    page = _text_source(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    page.write_bytes(page.read_bytes() + b"An afterthought typed below the fence.\n")
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"corrupt_no_copy": 1}
    original_fixity.walk(vault)
    original_fixity.run_pass(vault, budget=0)

    [finding] = _findings(vault)
    assert (finding.meta["state"], finding.path) == ("corrupt_no_copy", page.relative_to(vault).as_posix())


def _with_block(page: bytes) -> bytes:
    """The page as a store's projector writes it once the page has a relationship."""
    return relationship_files.splice_block(page, ["### Stored relationships", "- survey supports -> 1"])


@pytest.mark.parametrize("damage", (
    lambda page: _with_block(page.replace(b"rose overnight", b"fell overnight")),
    lambda page: _with_block(page.replace(b"rose overnight.\n", b"")),
    lambda page: _with_block(page + b"An afterthought typed below the fence.\n"),
    lambda page: _with_block(page) + b"An afterthought typed below the block.\n",
    lambda page: _with_block(page).replace(b"supports -> 1", b"supports -> 2"),
    lambda page: _with_block(page)[:-20],
    lambda page: page[:page.index(b"rose overnight")],
    lambda page: page.replace(b"The river", _with_block(b"") + b"The river"),
), ids=("text changed", "text shortened", "line above the block", "line below the block", "block edited", "block cut",
        "page cut", "block among the text"))
def test_a_relations_block_hides_no_damage_and_stops_no_pass(vault: Path, damage) -> None:
    """Catches a block that is set aside with something else, or one that no longer reads and ends the pass for every other original."""
    page = _text_source(vault)
    other = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault).outcomes == {"verified": 2}

    before = page.read_bytes()
    page.write_bytes(damage(before))
    assert page.read_bytes() != before
    assert original_fixity.run_pass(vault).outcomes == {"corrupt_no_copy": 1, "verified": 1}

    [finding] = _findings(vault)
    assert finding.path == page.relative_to(vault).as_posix() and other.read_bytes() == TRANSCRIPT


@pytest.mark.parametrize("linked", (False, True), ids=("no relationship", "a relationship"))
@pytest.mark.parametrize("text", (
    _with_block(b"# Gauge survey\n\nThe river rose overnight.\n"),
    b"The river rose overnight.\n<!-- evermatter:relations-end -->\nThat line ends a block.\n",
    b"The river rose overnight.\n<!-- evermatter:relations are kept here -->\nThat line is a comment.\n",
), ids=("a copy of a page with a block", "an end marker", "a start marker"))
def test_a_marker_line_of_an_imported_text_belongs_to_the_text(vault: Path, text: bytes, linked: bool) -> None:
    """Catches a check that takes a block out of the original itself, or that calls a text damaged for a marker line which it quotes."""
    planned = {"title": "Gauge survey", "original_path": "Notes/gauge-survey.md",
               "original_sha256": hashlib.sha256(text).hexdigest(), "original_bytes": len(text)}
    page = vault / "Knowledge Base" / "Sources" / "Gauge survey.md"
    sound = adopt.render_text_source(planned, text.decode(), date_iso="2026-11-01", collection=None).encode()
    written = _with_block if linked else bytes
    page.write_bytes(written(sound))
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}

    for damaged in (sound.replace(b"rose overnight", b"fell overnight"), sound.replace(b"The river rose overnight.\n", b"")):
        assert damaged != sound
        page.write_bytes(written(damaged))
        assert original_fixity.run_pass(vault).outcomes == {"corrupt_no_copy": 1}
    page.write_bytes(written(sound))
    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}


def test_the_next_pass_clears_a_report_that_a_relations_block_caused(vault: Path, monkeypatch) -> None:
    """Catches a false report of damage that stays with the owner although its page is sound and nobody touches it again."""
    page = _text_source(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    page.write_bytes(_with_block(page.read_bytes()))
    with monkeypatch.context() as earlier:
        # As the check read a page before it knew the block.
        earlier.setattr(relationship_files, "strip_last_block", lambda page: page)
        assert original_fixity.run_pass(vault).outcomes == {"corrupt_no_copy": 1}
    [finding] = _findings(vault)
    assert finding.meta["state"] == "corrupt_no_copy" and original_fixity.readiness(vault)["unresolved"] == 1

    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}
    assert _findings(vault) == [] and original_fixity.readiness(vault)["unresolved"] == 0


def test_a_linked_note_never_stops_the_walk_or_the_pass(vault: Path) -> None:
    _stored(vault, "Recordings")
    notes = vault / "Knowledge Base"
    (notes / "Tide log.md").write_text("# Tide log\n\nHigh water at 06:10.\n")
    (notes / "Tide log link.md").symlink_to(notes / "Tide log.md")
    (notes / "Gauge log.md").write_text("# Gauge log\n\nThe gauge read 2.4 m.\n")
    os.link(notes / "Gauge log.md", notes / "Gauge log copy.md")

    assert original_fixity.walk(vault) == 1
    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}


def test_a_restore_that_cannot_put_its_copy_in_place_tries_again_at_the_next_pass(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    _stored(vault, "Spares")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    trash = vault / "Knowledge Base" / "_trash"
    trash.write_bytes(b"")  # a file where the Trash folder goes, so the changed bytes have nowhere to go

    original.write_bytes(DAMAGED)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"corrupt_no_copy": 1}

    assert original.read_bytes() == DAMAGED
    [finding] = _findings(vault)
    [copy] = finding.meta["route"]
    assert (copy["source"], bool(copy.get("code"))) == ("stored_original", True)
    trash.unlink()
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}
    assert original.read_bytes() == TRANSCRIPT


def _count_downloads(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Record the store of each download of a stored version: the read that a kept copy exists to avoid."""
    downloads: list[str | None] = []
    real = media_store.write_stored_original

    def counted(vault, reference, sink, *, store=None, **options):
        downloads.append(store)
        return real(vault, reference, sink, store=store, **options)

    monkeypatch.setattr(media_store, "write_stored_original", counted)
    return downloads


def _damaged_with_a_blocked_trash(vault: Path) -> tuple[Path, Path]:
    """A cached original whose bytes changed, its pointer intact, and the Trash folder blocked: the restore finds a
    verified copy and cannot put it in place."""
    original = _stored(vault, "Recordings")
    _offload(vault, original)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    trash = vault / "Knowledge Base" / "_trash"
    trash.write_bytes(b"")
    original.write_bytes(DAMAGED)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"corrupt_no_copy": 1}
    return original, trash


def test_the_retry_after_a_failed_trash_move_reads_the_kept_copy_and_downloads_nothing(
        vault: Path, selected_store, monkeypatch: pytest.MonkeyPatch) -> None:
    """A replica download costs the owner egress and time: the retry must not pay it again for bytes already verified."""
    original, trash = _damaged_with_a_blocked_trash(vault)
    downloads = _count_downloads(monkeypatch)
    trash.unlink()

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    assert original.read_bytes() == TRANSCRIPT
    assert downloads == []
    [finding] = _findings(vault)
    assert [step["source"] for step in finding.meta["route"]] == ["kept_copy"]
    assert not original_fixity.kept_path(vault, hashlib.sha256(TRANSCRIPT).hexdigest()).exists()


def test_a_busy_restore_reuses_the_verified_download(
        vault: Path, selected_store, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter.cli_ops import OpError

    original = _stored(vault, "Recordings")
    _offload(vault, original)
    companion = original.with_name(original.name + ".md")
    current = companion.read_text()
    stale = current.replace(f"binary_size: {len(TRANSCRIPT)}", f"binary_size: {len(TRANSCRIPT) + 1}")
    stale = stale.replace(f"artifact_size: {len(TRANSCRIPT)}", f"artifact_size: {len(TRANSCRIPT) + 1}")
    assert stale != current
    companion.write_text(stale)
    original_fixity.walk(vault)
    companion.write_text(current)
    original.write_bytes(DAMAGED)
    downloads = _count_downloads(monkeypatch)
    guard = media_store._guard

    def temporarily_busy(root, operation):
        if operation == "original_fixity_restore":
            raise OpError("MUTATION_BUSY", "the vault boundary is busy", details={"committed": False})
        return guard(root, operation)

    with monkeypatch.context() as busy:
        busy.setattr(media_store, "_guard", temporarily_busy)
        original_fixity.run_pass(vault, budget=len(TRANSCRIPT))

    assert original.read_bytes() == DAMAGED
    assert len(downloads) == 1
    kept = original_fixity.kept_path(vault, hashlib.sha256(TRANSCRIPT).hexdigest())
    assert kept.read_bytes() == TRANSCRIPT
    [failed] = _findings(vault)
    assert failed.meta["route"][-1]["code"] == "MUTATION_BUSY"

    assert original_fixity.run_pass(vault, budget=len(TRANSCRIPT)).outcomes == {"restored": 1}

    assert original.read_bytes() == TRANSCRIPT
    assert len(downloads) == 1
    assert not kept.exists()
    [restored] = _findings(vault)
    assert [step["source"] for step in restored.meta["route"]] == ["kept_copy"]


def test_a_kept_copy_that_no_longer_hashes_to_the_binding_is_never_installed(
        vault: Path, selected_store, monkeypatch: pytest.MonkeyPatch) -> None:
    """The kept copy sits in private state for days: bytes that changed there must not replace the owner's original."""
    original, trash = _damaged_with_a_blocked_trash(vault)
    kept = original_fixity.kept_path(vault, hashlib.sha256(TRANSCRIPT).hexdigest())
    kept.write_bytes(DAMAGED)
    downloads = _count_downloads(monkeypatch)
    trash.unlink()

    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}

    assert original.read_bytes() == TRANSCRIPT
    assert downloads == [None]  # the pointer was read again: the kept copy failed its hash and was dropped
    [finding] = _findings(vault)
    [tried, used] = finding.meta["route"]
    assert (tried["source"], tried["refused"], used["source"]) == ("kept_copy", "hash_mismatch", "media_store")


def test_the_sweep_of_kept_copies_drops_the_stale_ones_of_every_batch_and_keeps_one_that_is_still_needed(vault: Path) -> None:
    """The sweep takes the copies a batch at a time: a copy past the first batch must be judged, not skipped or dropped."""
    digests = [hashlib.sha256(str(number).encode()).hexdigest() for number in range(450)]
    for digest in digests:
        original_fixity.kept_path(vault, digest).write_bytes(b"plaintext")
    with contextlib.closing(original_fixity._connect(vault)) as connection, connection:
        connection.execute("INSERT INTO originals(path, sha256, kind, binding, state) VALUES ('needs-its-copy', ?, 'file', "
                           "'binding', ?)", (digests[-1], original_fixity.CORRUPT_NO_COPY))

        original_fixity._drop_unneeded_kept_copies(vault, connection)

    kept = original_fixity.kept_path(vault, "0" * 64).parent.glob("*.kept")
    assert [path.name for path in kept] == [f"{digests[-1]}.kept"]


def test_the_sweep_of_kept_copies_asks_a_table_of_many_originals_through_an_index(vault: Path) -> None:
    """A sweep that scanned the table for each batch would cost every pass more as the archive grows."""
    with contextlib.closing(original_fixity._connect(vault)) as connection, connection:
        connection.executemany(
            "INSERT INTO originals(path, sha256, kind, binding, state) VALUES (?, ?, 'file', 'binding', ?)",
            [(f"file-{number}", hashlib.sha256(str(number).encode()).hexdigest(),
              original_fixity.CORRUPT_NO_COPY if number % 100 == 0 else original_fixity.VERIFIED) for number in range(20_000)])
        plan = " | ".join(step[3] for step in connection.execute(
            "EXPLAIN QUERY PLAN " + original_fixity._KEPT_NEEDED.format(values="(?, ?), (?, ?)"),
            ("a" * 64, "token", "b" * 64, "token")))

    assert "INDEX originals_restorable" in plan and "SCAN originals" not in plan


def test_the_sweep_of_kept_copies_gets_one_row_for_a_digest_that_many_unresolved_originals_share(vault: Path) -> None:
    """Aliases of one file share a digest: the answer must not grow with them, or a pass would read a row for each."""
    shared, other = hashlib.sha256(b"shared").hexdigest(), hashlib.sha256(b"other").hexdigest()
    with contextlib.closing(original_fixity._connect(vault)) as connection, connection:
        connection.executemany(
            "INSERT INTO originals(path, sha256, kind, binding, state) VALUES (?, ?, 'file', 'binding', ?)",
            [(f"alias-{number}", shared, original_fixity.CORRUPT_NO_COPY) for number in range(5_000)])

        answered = connection.execute(original_fixity._KEPT_NEEDED.format(values="(?, ?), (?, ?)"),
                                      (shared, "token", other, "token")).fetchall()

    assert [row[0] for row in answered] == [shared]


def test_a_kept_copy_goes_when_the_original_is_whole_again(vault: Path, selected_store) -> None:
    """A kept copy is the plaintext of an original: it must not outlive the finding that it served."""
    original, _trash = _damaged_with_a_blocked_trash(vault)
    kept = original_fixity.kept_path(vault, hashlib.sha256(TRANSCRIPT).hexdigest())
    assert kept.exists()

    original.write_bytes(TRANSCRIPT)  # the owner put the bytes back by hand
    original_fixity.run_pass(vault, budget=0)

    assert not kept.exists()


def test_a_replace_that_keeps_failing_keeps_one_trash_copy_of_the_changed_bytes(
        vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = _stored(vault, "Recordings")
    _stored(vault, "Spares")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    rename = original_fixity._rename

    def locked(*args, replace: bool = False, **kwargs):
        if replace:
            raise PermissionError("held open by another program")
        return rename(*args, replace=replace, **kwargs)

    monkeypatch.setattr(original_fixity, "_rename", locked)
    original.write_bytes(DAMAGED)
    for _ in range(3):
        assert original_fixity.run_pass(vault, budget=0).outcomes == {"corrupt_no_copy": 1}

    payloads = [data for name, data in _trash(vault).items() if not name.endswith(".meta.json")]
    assert payloads == [DAMAGED]
    monkeypatch.setattr(original_fixity, "_rename", rename)
    assert original_fixity.run_pass(vault, budget=0).outcomes == {"restored": 1}
    assert original.read_bytes() == TRANSCRIPT
    assert [data for name, data in _trash(vault).items() if not name.endswith(".meta.json")] == [DAMAGED]


def test_a_text_source_whose_fenced_text_never_matched_raises_no_alarm_until_it_matches(vault: Path) -> None:
    # Source pages rendered before 2026-10-25 fenced the text trimmed, so the hash of the file never matches.
    text = "Meeting notes from the gauge survey.\nThe river rose overnight.\n"
    planned = {"title": "Gauge survey", "original_path": "Notes/gauge-survey.md",
               "original_sha256": hashlib.sha256(text.encode()).hexdigest(), "original_bytes": len(text.encode())}
    page = vault / "Knowledge Base" / "Sources" / "Gauge survey.md"
    page.write_text(adopt.render_text_source(planned, text.rstrip(), date_iso="2026-10-01", collection=None))
    original_fixity.walk(vault)

    assert original_fixity.run_pass(vault).outcomes == {"unmatched": 1}
    assert original_fixity.run_pass(vault, budget=0).outcomes == {}
    assert _findings(vault) == []
    assert original_fixity.readiness(vault)["unresolved"] == 0
    assert original_fixity.status(vault)["counts"]["unmatched"] == 1

    page.write_text(adopt.render_text_source(planned, text, date_iso="2026-10-01", collection=None))
    assert original_fixity.run_pass(vault, budget=len(page.read_bytes())).outcomes == {"verified": 1}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="requires unprivileged POSIX permissions")
def test_a_note_the_walk_cannot_read_leaves_the_counts_unknown_with_the_failure_named(vault: Path) -> None:
    _stored(vault, "Recordings")
    note = vault / "Knowledge Base" / "Tide log.md"
    note.write_text("# Tide log\n\nHigh water at 06:10.\n")
    note.chmod(0)
    try:
        with pytest.raises(reserved_paths.ReservedPathLeafError):
            original_fixity.walk(vault)
        original_fixity.run_pass(vault)
        assert original_fixity.status(vault) == {"state": "unknown", "walk_error": "IO_REFUSED"}
        assert original_fixity.readiness(vault) == {"state": "unknown", "walk_error": "IO_REFUSED"}
        assert original_fixity.attention_findings(vault) == ([], "unknown")
        assert runtime_readiness._public_originals(original_fixity.readiness(vault)) == {
            "state": "unknown", "walk_error": "IO_REFUSED"}
    finally:
        note.chmod(0o644)

    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    assert original_fixity.readiness(vault) == {"state": "measured", "unresolved": 0}
    assert original_fixity.status(vault)["counts"]["verified"] == 1


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="requires unprivileged POSIX permissions")
def test_a_binding_that_cannot_be_read_keeps_its_original_for_the_next_pass(vault: Path) -> None:
    blob = _member_blob(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    family = vault / "Knowledge Base" / "Evidence" / "Device" / "Exports"
    manifest = next(family.rglob(f"*{archive_members.MANIFEST_SUFFIX}"))

    blob.unlink()
    manifest.chmod(0)
    try:
        result = original_fixity.run_pass(vault, budget=0)
    finally:
        manifest.chmod(0o644)

    assert (result.rescheduled, result.outcomes) == (1, {})
    assert original_fixity.status(vault)["last_pass_rescheduled"] == 1
    assert original_fixity.run_pass(vault, budget=0).outcomes.get("missing") == 1


def test_status_reads_unknown_until_the_first_pass_when_stale_and_off_with_the_switch(
    vault: Path, monkeypatch
) -> None:
    _stored(vault, "Recordings")
    assert original_fixity.status(vault) == {"state": "unknown"}
    assert original_fixity.readiness(vault) == {"state": "unknown"}
    assert original_fixity.attention_findings(vault) == ([], "unknown")

    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    status = original_fixity.status(vault)
    assert (status["state"], status["coverage"], status["counts"]["verified"]) == ("measured", "complete", 1)

    # A thread that stopped long ago leaves its last count, which is no answer now.
    with contextlib.closing(sqlite3.connect(original_fixity.table_path(vault))) as table, table:
        table.execute("UPDATE meta SET value = '1000.0' WHERE key = 'pass_at'")
    stale = {"state": "unknown", "last_pass_at": "1970-01-01T00:16:40+00:00"}
    assert (original_fixity.status(vault), original_fixity.readiness(vault)) == (stale, stale)
    assert original_fixity.attention_findings(vault) == ([], "unknown")

    monkeypatch.setenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", "1")
    assert original_fixity.status(vault) == {"state": "off"}
    assert original_fixity.readiness(vault) == {"state": "off"}
    assert original_fixity.attention_findings(vault) == ([], "unknown")
    assert original_fixity.start(vault) is None


def test_a_read_only_vault_defers_every_pass_until_the_mode_ends(vault: Path, monkeypatch) -> None:
    """A pass may restore an original into the vault, which would write to a vault frozen for a move."""
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    monkeypatch.setenv("EVERMATTER_ORIGINAL_FIXITY_PASS_SECONDS", "0.05")
    walked = threading.Event()
    monkeypatch.setattr(original_fixity, "walk", lambda _vault: walked.set())

    original_fixity.start(vault)
    try:
        assert not walked.wait(0.5)
        monkeypatch.delenv("EVERMATTER_VAULT_READ_ONLY")
        assert walked.wait(10)
    finally:
        original_fixity.stop()


def test_a_lost_table_is_rebuilt_from_the_bindings_and_still_finds_the_damage(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    original.write_bytes(DAMAGED)
    for leftover in original_fixity.table_path(vault).parent.iterdir():
        leftover.unlink()
    found = original_fixity.walk(vault)
    original_fixity.run_pass(vault, budget=0)
    assert original_fixity.status(vault)["counts"]["unverified"] == found
    original_fixity.run_pass(vault)

    # The expected hash comes from the binding, so a rebuilt table never adopts the damaged bytes.
    [finding] = _findings(vault)
    assert (finding.meta["state"], finding.meta["cause"]) == ("corrupt_no_copy", "unknown")


def test_the_walk_finds_every_bound_original_with_the_lexical_index_absent(vault: Path) -> None:
    _stored(vault, "Recordings")
    _member_blob(vault, b"A second member that only the archive holds.\n")
    lexical = lexstore.lexical_path(vault)
    for leftover in lexical.parent.glob(lexical.name + "*"):
        leftover.unlink()

    found = original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    assert not lexical.exists()
    assert original_fixity.status(vault)["counts"]["verified"] == found >= 2


def test_a_binding_rebound_since_the_walk_moves_nothing(vault: Path) -> None:
    original = _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)

    # The owner replaces the original and its binding together, as a governed replacement does.
    sidecar = original.with_name(original.name + ".md")
    sidecar.write_text(sidecar.read_text().replace(hashlib.sha256(TRANSCRIPT).hexdigest(),
                                                   hashlib.sha256(DAMAGED).hexdigest()))
    original.write_bytes(DAMAGED)
    assert original_fixity.run_pass(vault).outcomes == {}

    assert original.read_bytes() == DAMAGED
    assert _trash(vault) == {}
    assert _findings(vault) == []
    original_fixity.walk(vault)
    assert original_fixity.run_pass(vault).outcomes == {"verified": 1}


def test_a_stopped_pass_marks_its_counts_partial(vault: Path) -> None:
    _stored(vault, "Recordings")
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    stop = threading.Event()

    with pytest.raises(foreground_priority.BulkCancelled), foreground_priority.bulk(stop=stop):
        stop.set()  # the service stops while the pass runs
        original_fixity.run_pass(vault)

    status = original_fixity.status(vault)
    assert (status["state"], status["coverage"]) == ("measured", "partial")


def test_another_audience_never_receives_the_path_of_a_copy_outside_the_vault(vault: Path) -> None:
    from test_governance_egress import _external, write_rule, write_scope

    from evermatter.governance.principal import request_scope

    page = _text_source(vault)
    original_fixity.walk(vault)
    original_fixity.run_pass(vault)
    page.write_bytes(page.read_bytes().replace(b"rose overnight", b"fell overnight"))
    original_fixity.run_pass(vault)
    write_scope(vault)
    write_rule(vault, ceiling=0)

    with request_scope(_external()):
        [finding] = _findings(vault)

    assert finding.meta["route"] == [{"source": "import_again"}]
    assert finding.paths == [page.relative_to(vault).as_posix()]
