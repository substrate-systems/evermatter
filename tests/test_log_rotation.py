"""log.md size-triggered rotation: capped live log, byte-exact archives.

Every write op reads + rewrites log.md whole, so an unbounded activity log
makes every write O(log size). Rotation moves every entry older than the
newest ones that fit in a quarter of the threshold (at least
`LOG_ROTATE_KEEP_ENTRIES` while they fit in half) into
`Knowledge Base/_archive/logs/` (excluded from find/index walks AND the
incremental index paths) — append-only history is preserved byte-exact, just
relocated.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest

from evermatter import add as add_module
from evermatter import adopt as adopt_module
from evermatter import preserve as preserve_module
from evermatter import schema as schema_module
from evermatter import vault as vault_module
from evermatter.vault import (
    LOG_ROTATE_KEEP_ENTRIES,
    latest_operation_id,
    prepend_log_entry,
    rotate_log_if_needed,
)

HEADER = "# Knowledge Base activity log\n\nNewest first.\n\n---\n"


def _entry(i: int) -> str:
    return f"## [2026-01-01] note | Notes/probe-{i:04d}\n\nEntry body {i}.\n\n"


@pytest.fixture(params=["\n", "\r\n"], ids=["lf", "crlf"])
def log_newline(request: pytest.FixtureRequest) -> str:
    """Exercise both line endings a real vault carries.

    `log.md` is an ordinary markdown file in the user's vault, and any
    Windows editor that rewrites it leaves CRLF behind. `read_guarded_text`
    decodes raw bytes without newline translation, so rotation sees exactly
    what is on disk. Seeding through `write_text` hid that asymmetry: it
    emitted CRLF only on Windows, and `read_text` normalized it away again on
    the assertion side.
    """
    return str(request.param)


def _seed_log(vault: Path, n_entries: int, newline: str) -> tuple[Path, str]:
    log_file = vault / "Knowledge Base" / "log.md"
    entries = "".join(_entry(i) for i in range(n_entries))
    text = HEADER + entries
    log_file.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return log_file, text


def test_noop_under_threshold(vault: Path, log_newline: str) -> None:
    log_file, original = _seed_log(vault, 10, log_newline)
    assert rotate_log_if_needed(vault) is None
    assert log_file.read_text(encoding="utf-8") == original


def test_many_short_entries_stay_in_the_live_log(vault: Path, log_newline: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a rotation by the number of entries. The history of a page is read from the live log alone, so a page
    changed 150 saves ago would read as one that never changed."""
    monkeypatch.delenv("EVERMATTER_LOG_ROTATE_BYTES", raising=False)
    log_file, _ = _seed_log(vault, 300, log_newline)
    assert log_file.stat().st_size < vault_module.LOG_ROTATE_BYTES_DEFAULT
    history = {n: vault_module.read_log_entries(vault, f"Knowledge Base/Notes/probe-{n:04d}.md") for n in (150, 299)}
    assert [entry["summary"] for (entry,) in history.values()] == ["Entry body 150.", "Entry body 299."]

    assert vault_module.write_log_entry(
        vault, date_iso="2026-07-04", op="edit", rel_path_no_ext="Knowledge Base/Notes/probe-0001", body="One more.") is None

    assert log_file.read_bytes().count(b"## [") == 301
    assert not list((log_file.parent / "_archive" / "logs").glob("log-*.md"))
    assert {n: vault_module.read_log_entries(vault, f"Knowledge Base/Notes/probe-{n:04d}.md") for n in history} == history


def test_rotation_keeps_newest_and_archives_tail_byte_exact(
    vault: Path, monkeypatch: pytest.MonkeyPatch, log_newline: str
) -> None:
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    n = LOG_ROTATE_KEEP_ENTRIES + 37
    log_file, original = _seed_log(vault, n, log_newline)

    note = rotate_log_if_needed(vault)
    assert note and "_archive/logs/" in note

    live = log_file.read_text(encoding="utf-8")
    assert live.startswith(HEADER)
    assert log_file.stat().st_size <= 1000 // 2
    assert "Notes/probe-0000" in live  # newest-first: entry 0 is at the top

    archives = sorted((vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md"))
    assert len(archives) == 1
    archived = archives[0].read_text(encoding="utf-8")
    assert archived.count("## [") == n - live.count("## [")
    # Byte-exact preservation: live entries + archived tail == original entries.
    live_entries = live[len(HEADER):]
    tail_start = archived.find("## [")
    assert HEADER + live_entries + archived[tail_start:] == original


def test_second_rotation_is_noop(
    vault: Path, monkeypatch: pytest.MonkeyPatch, log_newline: str
) -> None:
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    _seed_log(vault, LOG_ROTATE_KEEP_ENTRIES + 5, log_newline)
    assert rotate_log_if_needed(vault) is not None
    # The kept part fits in half the threshold, so nothing is left to rotate.
    assert rotate_log_if_needed(vault) is None


def test_write_log_entry_triggers_rotation(
    vault: Path, monkeypatch: pytest.MonkeyPatch, log_newline: str
) -> None:
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    _seed_log(vault, LOG_ROTATE_KEEP_ENTRIES + 5, log_newline)
    warning = vault_module.write_log_entry(
        vault,
        date_iso="2026-07-04",
        op="edit",
        rel_path_no_ext="Knowledge Base/Notes/probe-0001",
        body="rotation trigger probe",
    )
    assert warning is None
    archives = list((vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md"))
    assert archives, "write_log_entry should have triggered a rotation"
    live = (vault / "Knowledge Base" / "log.md").read_text(encoding="utf-8")
    assert "rotation trigger probe" in live  # the new entry stays live


def test_a_source_save_rotates_a_log_past_the_threshold(
    vault: Path, source_schema: schema_module.SourceSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saves are the log's most frequent writer; one that skipped rotation let the log grow without bound."""
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    log_file, seeded = _seed_log(vault, LOG_ROTATE_KEEP_ENTRIES + 5, "\n")

    add_module.add(vault, source_schema, content="Tide table notes.", source_type="session", title="Tide tables")

    live = log_file.read_text(encoding="utf-8")
    assert log_file.stat().st_size <= 1000 // 2
    assert "Tide tables" in live  # the new entry stays live
    (archive,) = (vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md")
    # The save's entry is the newest live one, so the seeded entries resume in the archive after the rest.
    first_archived = _entry(live.count("## [") - 1)
    assert archive.read_text(encoding="utf-8").endswith(seeded[seeded.index(first_archived):])


def test_a_busy_log_rotates_once_and_then_waits_for_new_activity(
    vault: Path, source_schema: schema_module.SourceSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: rotation kept a fixed count of entries, so a log of ordinary entries stayed past the threshold
    after rotating, and every later save rotated again and wrote one more archive."""
    monkeypatch.delenv("EVERMATTER_LOG_ROTATE_BYTES", raising=False)
    log_file = vault / "Knowledge Base" / "log.md"
    entries = "".join(f"## [2026-01-01] note | Notes/probe-{i:04d}\n\n{'Entry body. ' * 54}\n\n" for i in range(201))
    log_file.write_bytes((HEADER + entries).encode("utf-8"))
    assert log_file.stat().st_size > vault_module.LOG_ROTATE_BYTES_DEFAULT

    for n in range(6):
        add_module.add(vault, source_schema, content=f"Tide table notes {n}.", source_type="session", title=f"Tide {n}")

    assert len(list((vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md"))) == 1
    assert log_file.stat().st_size < vault_module.LOG_ROTATE_BYTES_DEFAULT
    assert "Tide 5" in log_file.read_text(encoding="utf-8")


def test_a_log_of_large_entries_rotates_once_and_then_waits_for_new_activity(
    vault: Path, source_schema: schema_module.SourceSchema, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: rotation kept 50 entries whatever their size, so a log whose newest 50 entries passed the
    threshold stayed past it after rotating, and every later save rotated again and wrote one more archive."""
    monkeypatch.delenv("EVERMATTER_LOG_ROTATE_BYTES", raising=False)
    log_file = vault / "Knowledge Base" / "log.md"
    entries = [f"## [2026-01-01] note | Notes/probe-{i:04d}\n\n{'Entry body. ' * 256}\n\n" for i in range(60)]
    log_file.write_bytes((HEADER + "".join(entries)).encode("utf-8"))
    assert len("".join(entries[:LOG_ROTATE_KEEP_ENTRIES])) > vault_module.LOG_ROTATE_BYTES_DEFAULT

    for n in range(6):
        add_module.add(vault, source_schema, content=f"Tide table notes {n}.", source_type="session", title=f"Tide {n}")

    assert len(list((vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md"))) == 1
    assert log_file.stat().st_size < vault_module.LOG_ROTATE_BYTES_DEFAULT
    assert "Tide 5" in log_file.read_text(encoding="utf-8")


def test_an_evidence_capture_rotates_a_log_past_the_threshold(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Evidence captures write the log on their own path; one that skipped rotation let the log grow without bound."""
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    log_file, _ = _seed_log(vault, LOG_ROTATE_KEEP_ENTRIES + 5, "\n")

    preserve_module.preserve(
        vault, scope="Harbour", category="letters", filename="tide-notice.txt",
        content="The tide table moved an hour.", today=dt.date(2026, 1, 2),
    )

    live = log_file.read_text(encoding="utf-8")
    assert log_file.stat().st_size <= 1000 // 2
    assert "tide-notice.txt" in live  # the new entry stays live
    assert len(list((vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md"))) == 1


def test_an_evidence_capture_keeps_working_when_a_small_log_cannot_rotate(vault: Path) -> None:
    log_file, _ = _seed_log(vault, 1, "\n")
    archive = log_file.parent / "_archive" / "logs"
    archive.parent.mkdir(exist_ok=True)
    archive.write_text("The archive location is occupied.", encoding="utf-8")

    preserve_module.preserve(
        vault, scope="Harbour", category="letters", filename="tide-notice.txt",
        content="The tide table moved an hour.", today=dt.date(2026, 1, 2),
    )

    assert "tide-notice.txt" in log_file.read_text(encoding="utf-8")


def test_an_adoption_manifest_rotates_a_log_past_the_threshold(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Adoption writes the log on its own path; one that skipped rotation left an outgrown log in place."""
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    log_file, _ = _seed_log(vault, LOG_ROTATE_KEEP_ENTRIES + 5, "\n")

    report = adopt_module.adopt(vault, mode="save-manifest", today=dt.date(2026, 1, 2))

    live = log_file.read_text(encoding="utf-8")
    assert log_file.stat().st_size <= 1000 // 2
    assert report["manifest"]["path"].removeprefix("Knowledge Base/").removesuffix(".md") in live
    assert len(list((vault / "Knowledge Base" / "_archive" / "logs").glob("log-*.md"))) == 1


def test_log_rotation_plan_is_pure_deterministic_and_replay_stable(
    vault: Path, monkeypatch: pytest.MonkeyPatch, log_newline: str
) -> None:
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    _seed_log(vault, LOG_ROTATE_KEEP_ENTRIES + 5, log_newline)
    before = {
        path.relative_to(vault).as_posix(): path.read_bytes()
        for path in vault.rglob("*")
        if path.is_file()
    }

    kwargs = {
        "date_iso": "2026-07-14",
        "op": "note",
        "rel_path_no_ext": "Knowledge Base/Notes/Insights/replayable",
        "body": "Stable log operation.",
        "operation_token": "semantic-create:00000000-0000-4000-8000-000000000001",
    }
    first = vault_module.plan_log_writes(vault, **kwargs)
    second = vault_module.plan_log_writes(vault, **kwargs)

    assert first == second
    assert len(first.writes) == 2
    assert first.writes[0].path.parent.name == "logs"
    assert first.writes[1].path.name == "log.md"
    assert before == {
        path.relative_to(vault).as_posix(): path.read_bytes()
        for path in vault.rglob("*")
        if path.is_file()
    }

    vault_module.batch_atomic_write(first.writes, vault_root=vault)
    replay = vault_module.plan_log_writes(vault, **kwargs)
    assert tuple(write.path for write in replay.writes) == tuple(
        write.path for write in first.writes
    )
    assert tuple(write.content for write in replay.writes) == tuple(
        write.content for write in first.writes
    )


def test_log_entry_insertion_matches_the_logs_own_line_endings(log_newline: str) -> None:
    """A CRLF log must still insert newest-first, once, without mixing endings.

    `prepend_log_entry` proves idempotency by asking whether the rendered entry
    is already present. Rendering with LF against a CRLF log never matches, so a
    replayed write appended a duplicate; the separator lookup missed for the same
    reason and put the entry at the bottom, silently inverting newest-first.
    """
    log = (HEADER + _entry(0)).replace("\n", log_newline)
    kwargs = {
        "date_iso": "2026-08-19",
        "op": "edit",
        "rel_path_no_ext": "Knowledge Base/Notes/probe",
        "body": "probe body",
    }

    once = vault_module.prepend_log_entry(log, **kwargs)
    twice = vault_module.prepend_log_entry(once, **kwargs)

    assert once == twice, "replaying the same entry must not duplicate it"
    body = once[len(HEADER.replace("\n", log_newline)) :]
    assert body.lstrip(log_newline).startswith("## [2026-08-19]"), "newest entry goes first"
    naked_lf = once.replace("\r\n", "")
    assert ("\n" in naked_lf) is (log_newline == "\n"), "no mixed line endings"


def test_the_last_write_of_a_page_is_looked_for_in_the_newest_archives(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an older write that is taken for the last one, and a search that reads every archive there is. The name of
    an archive is a hash, so it does not say which one is newer."""
    page, other = "Knowledge Base/Notes/Insights/crane.md", "Knowledge Base/Notes/Insights/quay.md"
    archives = vault / "Knowledge Base" / "_archive" / "logs"
    archives.mkdir(parents=True, exist_ok=True)
    for token, day, written in (("f", "01", page), ("0", "03", page), ("9", "02", page), ("5", "04", other)):
        date = f"2026-01-{day}"
        text = prepend_log_entry(
            HEADER, date_iso=date, op="note", rel_path_no_ext=written.removesuffix(".md"), body="A write.",
            provenance={"version": 1, "path": written, "operation_id": day, "server_at": f"{date}T00:00:00+00:00"},
        )
        archive = archives / f"log-{token * 20}.md"
        archive.write_text(text, encoding="utf-8")
        rotated = dt.datetime.fromisoformat(f"{date}T00:00:00+00:00").timestamp()
        os.utime(archive, (rotated, rotated))
    read, bounded = [], vault_module.read_bounded_guarded_bytes

    def counted(root, target, **limits):
        if "_archive" in target:
            read.append(Path(target).stem[-1])
        return bounded(root, target, **limits)

    monkeypatch.setattr(vault_module, "read_bounded_guarded_bytes", counted)

    assert latest_operation_id(vault, page) == "03"
    assert read == ["5", "0"], "the archive of the page's last write ends the search"

    # Each archive counts as half of a full one at least. The bound ends the search before it finds the write.
    read.clear()
    monkeypatch.setattr(vault_module, "OPERATION_ID_ARCHIVE_BYTES", vault_module.LOG_ROTATE_BYTES_DEFAULT // 2)
    assert latest_operation_id(vault, page) is None
    assert read == ["5"]
    read.clear()
    monkeypatch.setattr(vault_module, "OPERATION_ID_ARCHIVE_BYTES", 10)
    assert latest_operation_id(vault, page) is None
    assert read == ["5"], "an archive past the bound is not passed over for an older one"


def test_the_latest_operation_id_of_a_page_is_found_in_the_live_log_before_any_archive(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_LOG_ROTATE_BYTES", "1000")
    page = "Knowledge Base/Notes/Insights/crane.md"

    def write(text: str, operation_id: str, server_at: str) -> str:
        return prepend_log_entry(
            text,
            date_iso="2026-01-01",
            op="note",
            rel_path_no_ext=page.removesuffix(".md"),
            body=f"Write {operation_id}.",
            provenance={"version": 1, "path": page, "operation_id": operation_id, "server_at": server_at},
        )

    # The page's only write is the oldest entry, so rotation moves it into an archive.
    text = write(HEADER, "op-old", "2026-01-01T00:00:00+00:00")
    for i in range(LOG_ROTATE_KEEP_ENTRIES + 5):
        text = prepend_log_entry(text, date_iso="2026-01-02", op="note", rel_path_no_ext=f"Notes/filler-{i}", body="Filler.")
    log_file = vault / "Knowledge Base" / "log.md"
    log_file.write_text(text, encoding="utf-8")
    assert rotate_log_if_needed(vault)
    assert "op-old" not in log_file.read_text(encoding="utf-8")

    assert latest_operation_id(vault, page) == "op-old"

    log_file.write_text(write(log_file.read_text(encoding="utf-8"), "op-new", "2026-02-01T00:00:00+00:00"), encoding="utf-8")
    assert latest_operation_id(vault, page) == "op-new"
    assert latest_operation_id(vault, "Knowledge Base/Notes/Insights/hoist.md") is None
