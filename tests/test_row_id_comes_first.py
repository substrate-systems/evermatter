"""The id that an edit takes stands before the row's key in each reply of the row tools.

Defect (2027-01-01): agents edited a row by its key, which the reply named before the row's id.
"""

from __future__ import annotations

from test_collection_store_service import service as service
from test_records_receipt_names_the_row import _tool
from test_records_receipt_names_the_row import served as served
from test_row_refusal import EDIT, _row, _serve


def _first_of(reply: dict, *names: str) -> str:
    return next(name for name in reply if name in names)


def test_a_reply_names_the_row_id_before_the_key(served, service, monkeypatch) -> None:
    async def run(client):
        added = await _tool(client, "add_record", {**EDIT, "item": {"title": "Panel shipment", "count": 1}})
        edited = await _tool(client, "edit_record", {**EDIT, "record": added["id"], "changes": {"count": 2}})
        return added, edited, await _row(client, "Panel shipment")

    added, edited, row = _serve(run, monkeypatch, service)
    for reply in (added, edited):
        assert _first_of(reply, "id", "item_key", "record_id") == "id", reply
        assert next(iter(reply)) == "user_summary", "the sentence for the person leads every reply"
    assert "record_id" in row and _first_of(row, "id", "record_id") == "id", row
