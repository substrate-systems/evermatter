import pytest
from test_collection_store_writer import CID  # noqa: F401
from test_collection_store_writer import store as store
from test_governance_egress import _external
from test_records_digest import packet_of
from test_records_title_lookup import add, create, lookup  # noqa: F401
from test_records_title_lookup import owner as owner

from evermatter import recall_summary, records_digest, row_name_index
from evermatter.collection_store import connection, runtime
from evermatter.governance.principal import request_scope


def test_restricted_reads_do_not_even_open_the_name_index(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(connection, "store_path", lambda _: store.handle.path)
    monkeypatch.setattr(runtime, "admitted", lambda _: True)
    create(store, CID, "Volumes", title_lookup=False, indexed=False)
    add(store, CID, "First", "Tin Cloud Lantern")
    assert row_name_index.run_pass(store.root)

    def answer():
        with request_scope(_external()):
            packet = packet_of()
            records_digest.for_packet(store.root, packet, turn="Tin Cloud Lantern")
            recall_summary.attach(packet)
        return packet, lookup(store, title="Tin Cloud Lantern", who=_external())

    monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")
    previous = answer()
    monkeypatch.delenv("EVERMATTER_RECALL_ROW_NAMES")
    monkeypatch.setattr(row_name_index, "snapshot", lambda *_: pytest.fail("read names"))
    assert answer() == previous
    assert "Tin Cloud Lantern" not in str(previous)
    assert "names" not in str(previous[0].get("limits")).lower()
