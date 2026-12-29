"""Names in a large store, with the time bounds that a service has."""

import time

import pytest
from test_collection_store_writer import store as store  # noqa: F401
from test_record_words import filled
from test_records_digest import packet_of
from test_records_title_lookup import lookup
from test_records_title_lookup import owner as owner

from evermatter import record_word_recall, records_digest, row_name_index, row_name_recall
from evermatter.governance.principal import owner_principal, request_scope

COLLECTIONS, NAMES, FIELDS = 100, 120_000, 12
WORDS = ("amber", "birch", "cedar", "delta", "ember", "fjord", "grove", "heron", "islet", "jetty")


def _rows(collection, count):
    """Rows with one name in each text field, each name of three words and its own number."""
    return [{"code": n, **{f"text{f}": f"{WORDS[n % 10]} {WORDS[f % 10]} {collection}x{n}x{f}" for f in range(FIELDS)}}
            for n in range(count)]


@pytest.fixture
def large(store, monkeypatch):  # noqa: F811
    fields = {"code": "integer", **{f"text{f}": "string" for f in range(FIELDS)}}
    each = NAMES // FIELDS // COLLECTIONS + 1
    collections = {f"list{c}": {"title": f"List {c}", "key": ["code"], "fields": fields, "rows": _rows(c, each)}
                   for c in range(COLLECTIONS)}
    collections["list7"]["rows"][3]["text0"] = "The Lantern's Hour"
    collections["list70"]["rows"][5]["text4"] = "Copper Kettle Repair Guide"
    seconds, settings = row_name_recall.SECONDS, records_digest.settings_for
    root = filled(store, monkeypatch, collections)
    # `filled` lifts the bounds of time. Here they are what is tested.
    monkeypatch.setattr(row_name_recall, "SECONDS", seconds)
    monkeypatch.setattr(records_digest, "settings_for", settings)
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    return root


@pytest.mark.timeout(1500)
def test_a_large_store_still_finds_a_written_name(large, store, monkeypatch):  # noqa: F811
    def slow(_root, _stems, _seconds):
        time.sleep(row_name_recall.SECONDS)  # A busy service lets this count run past its bound.

    monkeypatch.setattr(record_word_recall, "_uncommon", slow)
    for turn, name in (("Which shelf holds The Lantern's Hour at the moment?", "The Lantern's Hour"),
                       ("Please order a second copy of Copper Kettle Repair Guide.",
                        "Copper Kettle Repair Guide")):
        with request_scope(owner_principal(surface="mcp")):
            names = records_digest.lookup_names(large, packet_of(), turn, "")
        assert name in [group.text for held in names.groups.values() for group in held], turn
        assert sum(map(len, names.found.matches.values())) == 1
    for title in ("The Lantern's Hour", "Copper Kettle Repair Guide"):
        started, cpu = time.monotonic(), time.thread_time()
        found = lookup(store, title=title)
        took = f"wall {time.monotonic() - started:.2f} s, processor {time.thread_time() - cpu:.2f} s"
        assert [row["title"] for row in found.get("matches", ())] == [title], (took, found)
