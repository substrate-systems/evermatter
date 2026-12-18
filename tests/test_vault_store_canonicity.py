"""Canonicity rows of stored files (OpenSpec make-vault-store-canonical task 5.3)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import rollback_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import preserve
from evermatter.collection_store import connection
from evermatter.vault_store import rederive, write
from evermatter.vault_store.canonicity import Supersession

COPY_BIN = "Knowledge Base/Notes/compressed-image.png"
COPY_PAGE = COPY_BIN + ".md"
TRUE_BIN = "Knowledge Base/Notes/true-image.png"
TRUE_PAGE = TRUE_BIN + ".md"
COPY_BYTES = b"compressed copy"
TRUE_BYTES = bytes(range(32))


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def companion(binary: str, raw: bytes) -> bytes:
    """A sidecar in the shape `preserve` emits for a governed media artifact."""
    return preserve._render_sidecar(
        artifact_name=binary.rsplit("/", 1)[-1],
        scope="uploads",
        category="images",
        date_iso="2026-01-02T03:04:05+00:00",
        media_type="image",
        evidence_file=binary,
        extracted_by="upload",
        binary_sha256=sha(raw),
        binary_size=len(raw),
        governance_artifact_path=binary,
        governance_artifact_sha256=sha(raw),
        governance_artifact_size=len(raw),
    ).encode()


def rows(root, sql, *arguments):
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(sql, arguments).fetchall()


def canonicity(root, path):
    found = rows(
        root,
        "SELECT path, origin, sha256, size, format, derivation, derived_from_sha256, transform, revision "
        "FROM store_canonicity WHERE path = ?",
        path,
    )
    assert len(found) == 1
    return found[0]


def test_a_write_records_the_row_with_the_custody_origin_hash_size_and_format(stored, writer):  # noqa: F811
    sidecar = companion(COPY_BIN, COPY_BYTES)
    result = write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "test",
            puts=(write.PagePut(COPY_PAGE, sidecar),),
            binaries=(write.BinaryRecord(COPY_BIN, sha(COPY_BYTES), len(COPY_BYTES)),),
        ),
    )

    assert canonicity(stored, COPY_BIN) == (
        COPY_BIN,
        "governed write",
        sha(COPY_BYTES),
        len(COPY_BYTES),
        "image",
        "original",
        None,
        None,
        result.revision,
    )
    page = canonicity(stored, COPY_PAGE)
    assert page[2] == sha(sidecar)
    assert page[4] == "markdown"
    assert page[5] == "original"


def test_the_supersede_write_flips_a_false_original_to_derived_and_keeps_both_traceable(stored, writer):  # noqa: F811
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "test",
            puts=(write.PagePut(COPY_PAGE, companion(COPY_BIN, COPY_BYTES)),),
            binaries=(write.BinaryRecord(COPY_BIN, sha(COPY_BYTES), len(COPY_BYTES)),),
        ),
    )
    result = write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "supersede the compressed copy",
            puts=(write.PagePut(TRUE_PAGE, companion(TRUE_BIN, TRUE_BYTES)),),
            binaries=(write.BinaryRecord(TRUE_BIN, sha(TRUE_BYTES), len(TRUE_BYTES)),),
            supersessions=(Supersession(COPY_BIN, TRUE_BIN, "client-compression"),),
        ),
    )

    original = canonicity(stored, TRUE_BIN)
    copy = canonicity(stored, COPY_BIN)
    assert original[2] == sha(TRUE_BYTES)
    assert original[5] == "original"
    assert copy[2] == sha(COPY_BYTES)
    assert copy[5:] == ("derived", sha(TRUE_BYTES), "client-compression", result.revision)
    assert rows(
        stored,
        "SELECT path, sha256 FROM store_canonicity WHERE derived_from_sha256 = ?",
        sha(TRUE_BYTES),
    ) == [(COPY_BIN, sha(COPY_BYTES))]
    assert rows(
        stored,
        "SELECT operation, sha256, reason FROM store_audit WHERE path = ? AND reason = ?",
        COPY_BIN,
        write.SUPERSEDED_ORIGIN_REASON,
    ) == [("write", sha(COPY_BYTES), write.SUPERSEDED_ORIGIN_REASON)]


def test_an_older_build_ignores_the_owner_table_and_still_reads_the_store(stored):  # noqa: F811
    with closing(connection.open_reader(connection.store_path(stored), governed=False)) as reader:
        assert rows(
            stored, "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'store_canonicity'"
        ) == [("store_canonicity",)]
        # The older build's required owner version is 12. Its behind check only asks whether the
        # recorded version is lower, so the newer object neither fences nor changes its reads.
        assert not rederive.owner_schema_behind(
            reader, required_version=rederive.NAME_MENTIONS_OWNER_VERSION
        )
        assert reader.execute("SELECT body FROM store_pages WHERE path = ?", ("Knowledge Base/Notes/Alpha.md",)).fetchone()


def test_rollback_exports_the_rows_and_drops_the_owner_table(stored, tmp_path):  # noqa: F811
    export = tmp_path / "rollback-export"
    assert rollback_apply(stored, export) == 0

    exported = [json.loads(line) for line in (export / "canonicity.jsonl").read_text().splitlines()]
    assert {row["path"] for row in exported} >= {
        "Knowledge Base/Notes/Alpha.md",
        "Knowledge Base/Notes/Beta.md",
        "Knowledge Base/Notes/diagram.bin",
    }
    assert {row["origin"] for row in exported} == {"unknown"}
    with closing(sqlite3.connect(connection.store_path(stored))) as store:
        assert store.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_canonicity'"
        ).fetchone() is None


def write_pair(committer, copy_bin=COPY_BIN, true_bin=TRUE_BIN, copy_raw=COPY_BYTES, true_raw=TRUE_BYTES):
    copy_page = copy_bin + ".md"
    true_page = true_bin + ".md"
    write.commit(
        committer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "test",
            puts=(write.PagePut(copy_page, companion(copy_bin, copy_raw)),),
            binaries=(write.BinaryRecord(copy_bin, sha(copy_raw), len(copy_raw)),),
        ),
    )
    write.commit(
        committer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "supersede the compressed copy",
            puts=(write.PagePut(true_page, companion(true_bin, true_raw)),),
            binaries=(write.BinaryRecord(true_bin, sha(true_raw), len(true_raw)),),
            supersessions=(Supersession(copy_bin, true_bin, "client-compression"),),
        ),
    )
    return copy_page, true_page


def test_a_citation_of_a_superseded_copy_reads_the_true_original(stored, writer):  # noqa: F811
    from evermatter import commands

    copy_page, true_page = write_pair(writer)

    resolved = commands.op_get(stored, copy_page)

    assert resolved["path"] == true_page
    assert resolved["canonicity_resolution"] == {
        "cited_path": copy_page,
        "original_path": true_page,
        "transform": "client-compression",
    }


def test_a_citation_read_without_following_corrections_reads_the_copy(stored, writer):  # noqa: F811
    from evermatter import commands

    copy_page, true_page = write_pair(writer)

    exact = commands.op_get(stored, copy_page, follow_corrections=False)

    assert exact["path"] == copy_page
    assert "canonicity_resolution" not in exact


def test_a_superseded_original_that_is_later_superseded_resolves_through_the_chain(stored, writer):  # noqa: F811
    from evermatter import commands

    first_bin = "Knowledge Base/Notes/first-image.png"
    second_bin = "Knowledge Base/Notes/second-image.png"
    final_bin = "Knowledge Base/Notes/final-image.png"
    first_raw = b"first copy"
    second_raw = b"second copy"
    final_raw = b"final original"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "seed copies",
            puts=(
                write.PagePut(first_bin + ".md", companion(first_bin, first_raw)),
                write.PagePut(second_bin + ".md", companion(second_bin, second_raw)),
            ),
            binaries=(
                write.BinaryRecord(first_bin, sha(first_raw), len(first_raw)),
                write.BinaryRecord(second_bin, sha(second_raw), len(second_raw)),
            ),
        ),
    )
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "supersede first",
            puts=(write.PagePut(second_bin + ".md", companion(second_bin, second_raw)),),
            supersessions=(Supersession(first_bin, second_bin, "client-compression"),),
        ),
    )
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "supersede second",
            puts=(write.PagePut(final_bin + ".md", companion(final_bin, final_raw)),),
            binaries=(write.BinaryRecord(final_bin, sha(final_raw), len(final_raw)),),
            supersessions=(Supersession(second_bin, final_bin, "client-compression"),),
        ),
    )

    resolved = commands.op_get(stored, first_bin + ".md")

    assert resolved["path"] == final_bin + ".md"
    assert resolved["canonicity_resolution"]["original_path"] == final_bin + ".md"


def test_a_superseded_copy_resolves_by_the_recorded_path_after_the_original_changes(stored, writer):  # noqa: F811
    """An edit of the true original changes its hash; the copy still resolves by the recorded path."""
    from evermatter import commands

    copy_page, true_page = write_pair(writer)
    edited = bytes(range(64))
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "edit the true original",
            binaries=(write.BinaryRecord(TRUE_BIN, sha(edited), len(edited)),),
        ),
    )

    resolved = commands.op_get(stored, copy_page)

    assert resolved["path"] == true_page
    assert resolved["canonicity_resolution"]["original_path"] == true_page


def test_a_superseded_copy_resolves_to_the_recorded_path_not_a_hash_twin(stored, writer):  # noqa: F811
    """A second file with the original's bytes sorts first; the copy still names the recorded original."""
    from evermatter import commands

    copy_page, true_page = write_pair(writer)
    twin = "Knowledge Base/Notes/aaa-twin.png"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "a twin of the original's bytes",
            puts=(write.PagePut(twin + ".md", companion(twin, TRUE_BYTES)),),
            binaries=(write.BinaryRecord(twin, sha(TRUE_BYTES), len(TRUE_BYTES)),),
        ),
    )

    resolved = commands.op_get(stored, copy_page)

    assert resolved["path"] == true_page
    assert resolved["canonicity_resolution"]["original_path"] == true_page


def rename_outside(committer, src, dst, raw):
    """An outside rename as the importer records it: the new record and the old one's removal."""
    write.commit(
        committer,
        write.StoreChange(
            write.Origin.OUTSIDE_EDITOR,
            "an outside rename",
            puts=(write.PagePut(dst + ".md", companion(dst, raw)),),
            deletes=(write.PageDelete(src + ".md"),),
            binaries=(write.BinaryRecord(dst, sha(raw), len(raw)),),
            binary_deletes=(write.BinaryDelete(src, on_disk=True),),
        ),
    )


def test_a_superseded_copy_follows_an_outside_rename_of_its_original_by_hash(stored, writer):  # noqa: F811
    """The recorded original moved outside Evermatter; its sole hash match is the original."""
    from evermatter import commands

    copy_page, _ = write_pair(writer)
    moved = "Knowledge Base/Notes/renamed-true-image.png"
    rename_outside(writer, TRUE_BIN, moved, TRUE_BYTES)

    resolved = commands.op_get(stored, copy_page)

    assert resolved["path"] == moved + ".md"
    assert resolved["canonicity_resolution"]["original_path"] == moved + ".md"


def test_a_moved_original_with_a_hash_twin_leaves_the_copy_unresolved(stored, writer):  # noqa: F811
    """With the recorded path gone and two originals sharing the hash, no guess is made."""
    from evermatter import commands

    copy_page, _ = write_pair(writer)
    twin = "Knowledge Base/Notes/aaa-twin.png"
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "a twin of the original's bytes",
            puts=(write.PagePut(twin + ".md", companion(twin, TRUE_BYTES)),),
            binaries=(write.BinaryRecord(twin, sha(TRUE_BYTES), len(TRUE_BYTES)),),
        ),
    )
    rename_outside(writer, TRUE_BIN, "Knowledge Base/Notes/renamed-true-image.png", TRUE_BYTES)

    exact = commands.op_get(stored, copy_page)

    assert exact["path"] == copy_page
    assert "canonicity_resolution" not in exact


def test_store_open_repairs_rows_an_older_build_left_out_of_step(stored):  # noqa: F811
    from evermatter.collection_store.writer import CollectionWriter

    path = connection.store_path(stored)
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        write_pair(CollectionWriter(stored, handle))

    edited = "Knowledge Base/Notes/Beta.md"
    replacement = b"# Beta\n\nEdited by an older build.\n"
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DELETE FROM store_canonicity WHERE path = ?", ("Knowledge Base/Notes/Alpha.md",))
        raw.execute(
            "UPDATE store_pages SET body = ?, sha256 = ?, size = ? WHERE path = ?",
            (replacement, sha(replacement), len(replacement), edited),
        )
        raw.execute(
            "INSERT INTO store_canonicity(path, origin, sha256, size, format, derivation, revision) "
            "VALUES ('Knowledge Base/Notes/gone.md', 'unknown', ?, 1, 'markdown', 'original', 1)",
            (sha(b"gone"),),
        )

    with connection.open_writer(path, lease_check=lambda: True):
        pass

    alpha = rows(
        stored,
        "SELECT origin, sha256 FROM store_canonicity WHERE path = ?",
        "Knowledge Base/Notes/Alpha.md",
    )
    beta = rows(
        stored,
        "SELECT origin, sha256, size FROM store_canonicity WHERE path = ?",
        edited,
    )
    assert len(alpha) == 1
    assert alpha[0][0] == "unknown"
    assert len(alpha[0][1]) == 64
    assert beta == [("unknown", sha(replacement), len(replacement))]
    assert rows(
        stored,
        "SELECT 1 FROM store_canonicity WHERE path = ?",
        "Knowledge Base/Notes/gone.md",
    ) == []
    copy = rows(
        stored,
        "SELECT derivation, superseded_revision FROM store_canonicity WHERE path = ?",
        COPY_BIN,
    )
    assert len(copy) == 1
    assert copy[0][0] == "derived"
    assert copy[0][1] is not None


def test_a_withheld_true_original_leaves_the_copy_read_without_a_resolution(stored, writer):  # noqa: F811
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter import commands
    from evermatter.governance.principal import request_scope

    copy_page, true_page = write_pair(writer)
    restrict_external(stored, f'paths: ["{true_page}"]')

    with request_scope(EXTERNAL):
        exact = commands.op_get(stored, copy_page)

    assert exact["path"] == copy_page
    assert "canonicity_resolution" not in exact


def test_a_transcription_derived_page_is_a_reading_and_does_not_redirect(stored, writer):  # noqa: F811
    from evermatter import commands

    page = "Knowledge Base/Notes/recording-transcript.md"
    body = preserve._render_sidecar(
        artifact_name="recording.mp3",
        scope="uploads",
        category="audio",
        date_iso="2026-01-02T03:04:05+00:00",
        text="The words the client transcribed.",
        media_type="audio",
        extracted_by="client-transcription",
        transcription_of={
            "sha256": sha(TRUE_BYTES),
            "size": len(TRUE_BYTES),
            "content_type": "audio/mpeg",
        },
    ).encode()
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "record a transcription", puts=(write.PagePut(page, body),)),
    )

    row = rows(
        stored,
        "SELECT derivation, superseded_revision FROM store_canonicity WHERE path = ?",
        page,
    )
    assert row == [("derived", None)]
    exact = commands.op_get(stored, page)
    assert exact["path"] == page
    assert "canonicity_resolution" not in exact
