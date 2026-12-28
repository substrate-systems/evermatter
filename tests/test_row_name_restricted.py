from dataclasses import replace

import pytest
from test_collection_store_writer import CID  # noqa: F401
from test_collection_store_writer import store as store
from test_governance_egress import _external, _gov_dir, write_rule, write_scope
from test_records_digest import packet_of
from test_records_title_lookup import add, create, lookup  # noqa: F401
from test_records_title_lookup import owner as owner

from evermatter import recall_summary, records_digest, row_name_index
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


def test_a_hidden_collection_supplies_neither_a_match_nor_a_title_vote(store, monkeypatch):  # noqa: F811
    from test_record_words import filled, path
    from test_row_name_recall import BOOKS, entries, recall

    root = filled(store, monkeypatch, {
        cid: {**BOOKS, "title": title, "rows": [{"code": 1, "label": "Glimmer"}]}
        for cid, title in (("visible", "Screenings"), ("other", "Receipts"), ("hidden", "Screenings Archive"))
    })
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    assert not entries(recall(root, "did i like the screening glimmer?"))
    # Hiding this collection must remove its vote from the majority as well as withholding its row.
    write_scope(root, paths=path("Screenings Archive").removesuffix("/_collection.md") + "/**")
    write_rule(root, ceiling=0, audience="owner")
    entry, = entries(recall(root, "did i like the screening glimmer?"))
    assert entry["collection"]["title"] == "Screenings"
    assert entry["matched"]["rows"] == len(entry["rows"]) == 1
    assert not entries(recall(root, "did i like the archive glimmer?"))
