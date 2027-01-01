from dataclasses import replace

import pytest
from agent_surface import read_by_an_agent  # noqa: F401 - binds the surface for each test here
from test_collection_store_writer import CID  # noqa: F401
from test_collection_store_writer import store as store
from test_governance_egress import _external, _gov_dir, write_rule, write_scope
from test_records_digest import packet_of
from test_records_title_lookup import add, create, lookup  # noqa: F401
from test_records_title_lookup import owner as owner

from evermatter import access, recall_summary, records_digest, row_name_index
from evermatter import structured_collections as collections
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


def test_a_list_that_decides_each_row_is_never_told_as_checked(store, monkeypatch):  # noqa: F811
    """The owner's own rule withholds one row of a list. No name in that list is looked up, and the reply says so."""
    monkeypatch.setattr(connection, "store_path", lambda _: store.handle.path)
    monkeypatch.setattr(runtime, "admitted", lambda _: True)
    settings = records_digest.settings_for
    monkeypatch.setattr(records_digest, "settings_for", lambda root: replace(settings(root), deadline_s=60.0))
    create(store, CID, "Volumes", title_lookup=False, indexed=False)
    withheld = add(store, CID, "First", "Tin Cloud Lantern")
    add(store, CID, "Second", "Amber Kettle Song")
    assert row_name_index.run_pass(store.root)

    def answer(turn):
        packet = packet_of()
        records_digest.for_packet(store.root, packet, turn=turn)
        recall_summary.attach(packet)
        return packet

    unwritten = "Copper Finch Ladder"
    before = answer(unwritten)
    assert before["generation"]["row_names"] == "complete" and "names" not in str(before.get("limits")).lower()
    assert answer("Amber Kettle Song")["records"]

    write_scope(store.root, paths="Records/unused/**")
    scope = _gov_dir(store.root) / "scopes" / "patterns.yaml"
    scope.write_text(scope.read_text() + f'refs: ["{collections.record_ref(CID, withheld["item_key"])}"]\n')
    write_rule(store.root, ceiling=0, audience="owner")
    after = answer(unwritten)
    assert after["generation"]["row_names"] == "uncovered" and recall_summary._LIMIT_NAMES_UNCHECKED in after["limits"]
    # The same reply for the withheld row, for the row that the rule leaves alone, and for a name that no row has.
    assert answer("Tin Cloud Lantern") == answer("Amber Kettle Song") == after


def test_unreadable_access_rules_are_never_told_as_checked(store, monkeypatch):  # noqa: F811
    """The rules of the store cannot be read and none stood before, so no list is open to the lookup."""
    monkeypatch.setattr(connection, "store_path", lambda _: store.handle.path)
    monkeypatch.setattr(runtime, "admitted", lambda _: True)
    settings = records_digest.settings_for
    monkeypatch.setattr(records_digest, "settings_for", lambda root: replace(settings(root), deadline_s=60.0))
    create(store, CID, "Volumes", title_lookup=False, indexed=False)
    add(store, CID, "First", "Tin Cloud Lantern")
    assert row_name_index.run_pass(store.root)
    packet = packet_of()
    records_digest.for_packet(store.root, packet, turn="Tin Cloud Lantern")
    assert packet["generation"]["row_names"] == "complete" and packet["records"]

    monkeypatch.setattr(access, "_policy_state", lambda root: ("unread", access._empty_policy(), True))
    packet = packet_of()
    records_digest.for_packet(store.root, packet, turn="Tin Cloud Lantern")
    recall_summary.attach(packet)
    assert not packet.get("records") and packet["generation"]["row_names"] != "complete"
    assert recall_summary._LIMIT_NAMES_UNCHECKED in packet["limits"]
