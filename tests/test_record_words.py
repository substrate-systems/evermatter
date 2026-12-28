"""The words of a turn find rows inside Records collections.

The cases are data (`fixtures/record_words/cases.json`): invented collections, rows, a turn and the rows that recall
must serve for it. This file only builds that world in a store and compares the `records` block with the expectation.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from test_collection_link_values import _ready
from test_collection_row_references import path
from test_collection_store_writer import store as store  # noqa: F401
from test_context_catalogue import _built
from test_records_bulk_upsert import EVIDENCE, _evidence
from test_records_digest import lead, packet_of
from test_working_set_index import _seed_structure

from evermatter import lexstore, memory_refs, record_word_index, record_words, records_digest, row_name_recall
from evermatter.collection_store import connection, runtime
from evermatter.governance.principal import owner_principal, request_scope

DATA = json.loads((Path(__file__).parent / "fixtures/record_words/cases.json").read_text(encoding="utf-8"))
COLLECTIONS, CASES = DATA["collections"], DATA["cases"]
WEAK = {"lexical_partial"}
SPACE = uuid.UUID("7d0d5c1e-0000-4000-8000-000000000001")


def identity(*parts) -> str:
    return str(uuid.uuid5(SPACE, "/".join(map(str, parts))))


def manifest(name: str, spec: dict) -> str:
    fields = ""
    for field, kind in spec["fields"].items():
        shape = f"enum, enum: [{', '.join(kind[5:].split(','))}]" if kind.startswith("enum:") else kind
        fields += f"    {field}: {{type: {shape}{', required: true' if field in spec['key'] and not spec.get('optional_key') else ''}}}\n"
    order = f"indexes:\n  newest:\n    keys: [{{field: {spec['order']}}}]\n" if "order" in spec else ""
    return (f"---\ntype: collection\nexomem_id: {identity(name)}\ntitle: {spec['title']}\nsemantic_profile: records\n"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\nview_mode: summary\n"
            "storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
            f"item_schema:\n  natural_key: [{', '.join(spec['key'])}]\n  fields:\n{fields}{order}---\n")


def rows_of(spec: dict) -> list[dict]:
    """The named rows first and the filler after them, so that the newest rows never hold the answer by chance."""
    rows = list(spec["rows"])
    for filler in spec.get("filler", ()):
        fields = {field: value for field, value in filler.items() if field != "count"}
        rows += [{field: value.format(n=n) if isinstance(value, str) else value for field, value in fields.items()}
                 for n in range(1, filler["count"] + 1)]
    return rows


def assert_same_result(some, whole) -> None:
    """The rules give the same from the rows that an index offers as from every row.

    Of a word past the bound only some rows are read, so only some of its lists are known.
    """
    assert some._replace(left_in={}) == whole._replace(left_in={})
    for word, lists in some.left_in.items():
        assert lists == whole.left_in[word] or sum(lists.values()) > record_words.WORD_ROWS and lists.keys() <= whole.left_in[word].keys()


def filled(store, monkeypatch, collections: dict[str, dict]) -> Path:  # noqa: F811
    """A vault whose store holds these collections, with every row indexed and the lookup turned on."""
    monkeypatch.setattr(connection, "store_path", lambda root: store.handle.path)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_RECALL_RECORD_WORDS", "on")
    # The cases are about which rows are served. A loaded machine must not turn one into a question of time.
    settings = records_digest.settings_for
    monkeypatch.setattr(records_digest, "settings_for", lambda root: replace(settings(root), deadline_s=60.0))
    monkeypatch.setattr(row_name_recall, "SECONDS", 60.0)
    _seed_structure(store.root)
    _evidence(store.root)
    _built(store.root).close()
    lexstore.ensure_fresh(store.root)
    for name, spec in collections.items():
        store.create_collection(path(spec["title"]), manifest(name, spec), why="declare", scaffold=False)
        guards = store.inspect_collection(identity(name))["lifecycle_guards"]
        with request_scope(owner_principal()):
            store.bulk_upsert_records(identity(name), rows=[{"item": row} for row in rows_of(spec)], why="import",
                                      source=EVIDENCE, expected_container_hash=guards["expected_container_hash"])
        _ready(store, identity(name))
    # This test process holds the store by its own writer, not by a service lease.
    monkeypatch.setattr(runtime, "admitted", lambda root: True)
    assert record_word_index.run_pass(store.root)
    return store.root


@pytest.fixture
def world(store, monkeypatch):  # noqa: F811
    return filled(store, monkeypatch, COLLECTIONS)


def served(root: Path, case: dict) -> dict[str, dict]:
    """The block's entries by collection name, for the reach that the case states."""
    leads = [lead(evidence=(route,), match="partial" if route in WEAK else "resolved", manifest=path(COLLECTIONS[name]["title"]), title=COLLECTIONS[name]["title"],
                  ref=memory_refs.memory_ref(identity(name))) for name, route in case.get("reached", {}).items()]
    packet = packet_of(*leads)
    with request_scope(owner_principal()):
        records_digest.for_packet(root, packet, turn=case["turn"])
    # File collections are never covered, and the structure that this vault starts with may hold some.
    assert packet["generation"]["record_words"] in ("complete", "uncovered")
    names = {spec["title"]: name for name, spec in COLLECTIONS.items()}
    return {names[entry["collection"]["title"]]: entry for entry in packet.get("records", {}).get("entries", [])}


def fault(case: dict, entries: dict[str, dict]) -> str | None:
    """What the block got wrong for this case, or None."""
    if list(entries) != list(case["expect"]):
        return f"entries {list(entries)}, not {list(case['expect'])}"
    for name, want in case["expect"].items():
        keys = [row["key"] for row in entries[name].get("rows", [])]
        if "rows" in want and keys != want["rows"]:
            return f"{name} gave {keys[:4]}, not {want['rows']} (state {entries[name]['state']})"
        first = want.get("first", [])
        if keys[:len(first)] != first:
            return f"{name} began with {keys[:3]}, not {first} (state {entries[name]['state']})"
        if want.get("then_newest"):
            rest = keys[len(first):]
            if not rest or rest != sorted(rest, reverse=True):
                return f"{name} did not go on with the newest rows: {rest}"
    return None


def test_every_case_serves_the_expected_rows(world):
    """One world for all cases: they only read, and building it is the slow part."""
    # A case that sets page counts is run against the rules (`test_record_word_rules`), not against this small vault.
    cases = [case for case in CASES if "pages" not in case]
    faults = {case["id"]: found for case in cases if (found := fault(case, served(world, case)))}
    assert not faults, f"{len(faults)} of {len(cases)} cases:\n" + "\n".join(
        f"- {case}: {found}" for case, found in faults.items())
