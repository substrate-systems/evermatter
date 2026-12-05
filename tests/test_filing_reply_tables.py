"""A finished filing run names the tables of the data files it filed (OpenSpec start-records-from-saved-files, 1.2).

The run files invented exports from a stage, as a Cloud import leaves one, across several pages of its scan. The two
bounds are made small so that one short run passes both: the bytes read, and the files listed.
"""

from __future__ import annotations

import json

from test_adoption_file import _file_to_the_end
from test_adoption_file import small_pages as small_pages  # noqa: F401 - the fixture, by name
from test_adoption_paging import PDF, _stage

from exomem import table_calls


def export(number: int) -> bytes:
    """A club export of one table. Every export has the same size, so the byte limit falls on the same count of files
    whatever order the scan files them in."""
    return json.dumps({"club": {"members": [{"id": f"{number}-{n}", "name": f"Member {n}"} for n in range(3)]}}).encode()


def test_a_filing_run_lists_the_tables_of_its_files_until_the_bytes_and_the_file_limits(vault, monkeypatch):
    files = {f"export{n}.json": export(n) for n in range(6)}
    files["minutes.pdf"] = PDF
    # The fourth export read passes the byte limit, so the two after it are not checked; three files fit the list.
    monkeypatch.setattr(table_calls, "FILING_READ_BYTES", 4 * len(export(0)) - 1)
    monkeypatch.setattr(table_calls, "FILING_FILES", 3)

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
