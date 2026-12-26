"""A row that adds fields keeps all the collection's earlier due-list claims."""

import json
import os
import pickle

import pytest

from evermatter.due_state import STATE_FILENAME
from evermatter.stored_rows import Address
from write_conformance import cli, served

pytestmark = pytest.mark.skipif(served.BINARY not in os.environ, reason="no save engine")


@pytest.mark.parametrize(("case", "number", "untouched", "written"), [
    ("add_record/new_field_of_the_fixture", 0, "rope", "oars"),
    ("edit_record/new_fields", 2, "maul", "mallet"),
])
def test_new_fields_keep_earlier_claims(tmp_path, case, number, untouched, written):
    cli.main(["--candidate", "served", "--layout", "root", "--case", case, "--out", str(tmp_path)])
    address = Address("state", "file", (STATE_FILENAME,))
    claims = {}
    for role in ("reference", "candidate"):
        [capture] = tmp_path.rglob(f"{role}.pickle")
        trace = pickle.loads(capture.read_bytes())
        before = trace["opening"][address]
        for step in trace["steps"]:
            after = step["changed"].get(address, before)
            if step["at"] == (case, number):
                assert step["says"] == "saved"
                if role == "candidate":
                    assert step["python_made"] is None
                old = json.loads(before[0])["claims"]
                new = json.loads(after[0])["claims"]
                [path] = [path for path, claim in new.items() if old.get(path, {}).get("manifest_stable_hash")
                          and claim["manifest_stable_hash"] != old[path]["manifest_stable_hash"]]
                field = "item" if number == 0 else "tool"
                old_items = {item["values"][field]: item for item in old[path]["items"]}
                new_items = {item["values"][field]: item for item in new[path]["items"]}
                assert new_items.get(untouched) == old_items[untouched], "the earlier claim was lost"
                assert written in new_items
                claims[role] = new[path]
                break
            before = after
    assert claims["reference"] == claims["candidate"]
