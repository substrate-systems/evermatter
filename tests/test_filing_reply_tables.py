"""A finished filing run names the tables of the data files it filed (OpenSpec start-records-from-saved-files, 1.2).

The run files invented exports from a stage, as a Cloud import leaves one, across several pages of its scan. The two
bounds are made small so that one short run passes both: the bytes read, and the files listed.
"""

from __future__ import annotations

import json

from test_adoption_file import _file_to_the_end
from test_adoption_file import small_pages as small_pages  # noqa: F401 - the fixture, by name
from test_adoption_paging import PDF, _stage
from test_root_store import stored_root as stored_root  # noqa: F401 - the fixture, by name

from evermatter import commands, source_inspection, table_calls
from evermatter import vault as vault_module
from evermatter.collection_store import importer
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.operation_entries import unspell_call
from evermatter.vault_store import read as store_read
from evermatter.writer_lease import invoke_command


def export(number: int) -> bytes:
    """A club export of one table. Every export has the same size, and so has every page that fences one."""
    return json.dumps({"club": {"members": [{"id": f"{number}-{n}", "name": f"Member {n}"} for n in range(3)]}}).encode()


def test_a_filing_run_lists_the_tables_of_its_files_until_the_bytes_and_the_file_limits(vault, monkeypatch):
    files = {f"export{n}.json": export(n) for n in range(6)}
    files["minutes.pdf"] = PDF
    monkeypatch.setattr(table_calls, "FILING_FILES", 3)
    filing = table_calls.filing_reply

    def reply_with_room_for_three_pages(root, filed):
        filed = list(filed)
        # The reply counts the bytes of each page that it reads. Every export's page has the same size, so the fourth
        # page read passes the byte limit whatever the filing order, and the two after it are not checked.
        page = max((root / path).stat().st_size for name, path, _artifact in filed if name.endswith(".json"))
        monkeypatch.setattr(table_calls, "FILING_READ_BYTES", 4 * page - 1)
        return filing(root, filed)

    monkeypatch.setattr(table_calls, "filing_reply", reply_with_room_for_three_pages)

    done = _file_to_the_end(vault, _stage(vault, files))

    assert done["filing"] == "done"
    tables = done["tables"]
    assert len({entry["file"] for entry in tables["files"]}) == 3
    assert all(entry["file"] in files and entry["path"].endswith(".md") for entry in tables["files"])
    assert all([(row["rows_path"], row["rows"]) for row in entry["listed"]] == [("club.members[]", 3)]
               for entry in tables["files"])
    assert (tables["more_files"], tables["not_checked"]) == (1, 2)
    assert "2 data files were not checked" in tables["text"]


def test_a_filing_run_of_no_data_file_names_no_table(vault):
    done = _file_to_the_end(vault, _stage(vault, {"minutes.pdf": PDF}))
    assert done["filing"] == "done" and "tables" not in done


def test_a_filing_reply_reads_no_file_over_the_inspection_limit_and_names_such_files_as_unlisted(vault, monkeypatch):
    """Defect: the reply read each page that fences a large file whole, counted none of it toward the read limit, and
    said that every one of those files holds tables while it listed none of their tables."""
    monkeypatch.setattr(source_inspection, "DATASET_PREVIEW_BYTES", 4096)
    monkeypatch.setattr(importer, "_FENCED_PAGE_ROOM", 4096)  # what a page's own lines take beside the original
    monkeypatch.setattr(table_calls, "FILING_READ_BYTES", 8192)
    loans = "id,title,due\n" + "".join(f"{n},Book {n},2026-12-{n % 28 + 1:02d}\n" for n in range(600))
    files = {f"loans{n}.csv": loans.encode() for n in range(4)}
    read: list[int] = []
    guarded, filing = vault_module.read_guarded_bytes, table_calls.filing_reply

    def counted(root, path):
        data, guard = guarded(root, path)
        read.append(len(data))
        return data, guard

    def reply_that_counts(*args, **kwargs):
        monkeypatch.setattr(vault_module, "read_guarded_bytes", counted)
        try:
            return filing(*args, **kwargs)
        finally:
            monkeypatch.setattr(vault_module, "read_guarded_bytes", guarded)

    monkeypatch.setattr(table_calls, "filing_reply", reply_that_counts)

    tables = _file_to_the_end(vault, _stage(vault, files))["tables"]

    assert sum(read) <= table_calls.FILING_READ_BYTES
    assert (tables["too_large"], tables["not_checked"]) == (4, 0)
    assert "hold tables" not in tables["text"]
    assert len(tables["files"]) == 4 and all(entry["listed"] is None for entry in tables["files"])


def test_the_preview_that_a_store_mode_vault_lists_for_a_filed_file_reads_it(stored_root):
    """Defect: a store-mode vault keeps the filed page in its store, which the importer's file guard cannot witness,
    so the preview listed for the file just filed answered IMPORT_SOURCE_NOT_FOUND."""
    loans = "loan_id,title,due\nL1,Atlas,2026-12-01\nL2,Herbal,2026-12-03\nL3,Rain,2026-12-05\n"
    with request_scope(owner_principal(surface="mcp")):
        filed = _file_to_the_end(stored_root, _stage(stored_root, {"loans.csv": loans.encode()}))
        [entry] = filed["tables"]["files"]
        assert store_read.serves(stored_root, entry["path"])

        [table] = entry["listed"]
        tool, arguments = table["preview"]["tool"], table["preview"]["args"]
        if not any(command.name == tool for command in commands.COMMANDS):
            tool, arguments = unspell_call(tool, arguments, "public")
        command = next(command for command in commands.COMMANDS if command.name == tool)
        reply = invoke_command(command, stored_root, **arguments)

    assert reply["rows"]["total"] == 3 and reply["draft"]["operation"] == "create"


def test_the_draft_of_a_file_filed_into_a_store_mode_vault_takes_the_name_it_was_handed_over_with(stored_root):
    """Defect: the draft read the page's front matter through the fenced original, found no name there, and took the
    dated page name ("2026-12-06-library-loans") as the collection's title."""
    loans = "loan_id,title\nL1,Atlas\nL2,Herbal\n"
    with request_scope(owner_principal(surface="mcp")):
        filed = _file_to_the_end(stored_root, _stage(stored_root, {"library-loans.csv": loans.encode()}))
        [entry] = filed["tables"]["files"]
        assert entry["path"].rsplit("/", 1)[-1] != "library-loans.md"  # the page has a dated name
        [table] = entry["listed"]
        tool, arguments = table["preview"]["tool"], table["preview"]["args"]
        if not any(command.name == tool for command in commands.COMMANDS):
            tool, arguments = unspell_call(tool, arguments, "public")
        command = next(command for command in commands.COMMANDS if command.name == tool)
        reply = invoke_command(command, stored_root, **arguments)

    assert reply["draft"]["title"] == "library-loans"
