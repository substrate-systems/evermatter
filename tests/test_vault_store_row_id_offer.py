"""An edit refused for its row id offers only a way that works, over a served store that holds the vault's pages.

The request thread of a served store binds no store, so a read of the row's collection there has to say so.
The cases are those of `test_write_row_id_offer`, which runs them where pages are files.
"""

from __future__ import annotations

import pytest
from test_collection_store_idle_background import release_on_idle
from test_collection_store_migration import PLANNING
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import store_thread, worker_writes
from test_write_no_loss import _mcp
from test_write_row_id_offer import every_case, plan_rows, record_rows, take

from evermatter import structured_collections, write_intake_target, writer_lease
from evermatter.collection_store import capability

pytestmark = pytest.mark.timeout(300)


def loans(root, mcp):
    """A collection that its first row created, named by its title."""
    return record_rows(root, mcp, "Loans", {
        "item": {"tool": "Ladder", "holder": "Tamlin"}, "new_collection": {"natural_key": ["tool"]},
    }, {"item": {"tool": "Saw", "holder": "Tamlin"}}, "holder", "Orla", "Wren")


@pytest.mark.parametrize("named_by", ["title", "path"])
@pytest.mark.parametrize("kind", ["record", "plan"])
@every_case
def test_a_refused_row_id_offers_only_a_way_that_works_where_the_store_holds_the_pages(
    stored, monkeypatch, case, kind: str, named_by: str,  # noqa: F811
) -> None:
    """Defect: with the collection named by its title, the redeem could not tell which collection it was, so even an
    offer with its slot filled right was refused as unverified."""
    worker_writes(monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    plan_title = structured_collections.load_manifest(stored, stored / PLANNING).title
    with store_thread(stored):
        mcp = _mcp(monkeypatch)
        if kind == "record":
            rows = loans(stored, mcp)
            if named_by == "path":
                rows.collection = "Knowledge Base/Records/Loans/_collection.md"
        else:
            rows = plan_rows(stored, mcp, plan_title if named_by == "title" else PLANNING)
        case(rows)


def test_a_redeem_lands_after_the_store_went_idle(stored, monkeypatch) -> None:  # noqa: F811
    """A store that gave its lease back refuses a read that will not open it, which is no target that cannot be read."""
    worker_writes(monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_IDLE_SECONDS", "60")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")  # the lease loop wakes every second
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_PREFERRED", "0")  # a preferred writer keeps an idle lease
    with store_thread(stored):
        rows = loans(stored, _mcp(monkeypatch))
        refusal = rows.edit(rows.head(), rows.wanted)["error"]
        release_on_idle(writer_lease.get_manager())

        landed = rows.saved(take(rows, refusal["kept"]["redeem"], rows.row_id))

        assert (landed["redeemed"]["state"], rows.value()) == ("applied", rows.wanted)


def test_a_redeem_whose_collection_cannot_be_read_stays_unverified(stored, monkeypatch) -> None:  # noqa: F811
    """The one refusal that says so keeps its place: nothing runs where the row's collection gives no answer."""
    worker_writes(monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    with store_thread(stored):
        rows = loans(stored, _mcp(monkeypatch))
        refusal = rows.edit(rows.head(), rows.wanted)["error"]

        def unreadable(*_args, **_kwargs):
            raise OSError("the collection could not be read")

        with monkeypatch.context() as broken:
            broken.setattr(write_intake_target, "_row_key", unreadable)
            refused = take(rows, refusal["kept"]["redeem"], rows.row_id)["error"]

        assert refused["code"] == "KEPT_SAVE_TARGET_UNVERIFIED"
        assert rows.value() == "Tamlin"
