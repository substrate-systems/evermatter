"""What recall says about rows that the words of a turn found: the entry, its call, the summary, the limits, the next step.

Which rows are found is the matter of `test_record_word_rules` and `test_record_words`. The world is theirs.
"""

from __future__ import annotations

import ast
import itertools
import json
import random
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from agent_surface import read_by_an_agent  # noqa: F401 - binds the surface for each test here
from fastmcp.tools.base import default_serializer
from test_collection_store_writer import store as store  # noqa: F401
from test_record_words import COLLECTIONS, filled, identity, path
from test_record_words import world as world  # noqa: F401
from test_records_digest import lead, packet_of

from evermatter import (
    capabilities,
    command_surface,
    commands,
    memory_refs,
    read_next_action,
    recall_fit,
    recall_summary,
    record_word_index,
    record_word_recall,
    records_digest,
    records_rows,
    server_rest,
)
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import runtime
from evermatter.query_engine.errors import QueryError

CABLE = "do i already own a zorblex cable?"
INDEXED = record_word_index.offered
CHECKS: list[tuple] = []
#: The writer handle of the world's store, which the tool's own query is served from.
SERVED: dict = {}


@pytest.fixture(autouse=True)
def words_alone(monkeypatch):
    """These assertions isolate the word lookup, including its off switch and its own gaps."""
    monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")


def check(*cases):
    """One statement about the reply. All run on one world, because building it is the slow part."""
    def keep(function):
        CHECKS.extend((function, (case,)) for case in cases) if cases else CHECKS.append((function, ()))
        return function
    return keep


def reached(name: str, match: str = "resolved", evidence: tuple[str, ...] = ("exact_alias",), collections=COLLECTIONS) -> dict:
    title = collections[name]["title"]
    return lead(match=match, evidence=evidence, manifest=path(title), title=title, ref=memory_refs.memory_ref(identity(name)))


def recalled(root, turn: str, *items, focus: str = "", **packet) -> tuple[dict, list]:
    """The packet as recall leaves it for these leads, and the cuts that the next step may use."""
    out = packet_of(*items, **packet)
    with request_scope(owner_principal()):
        # `query` runs the call of an entry as the grouped command takes it.
        with capabilities.active_surface(server_rest.surface()):
            cuts = records_digest.for_packet(root, out, turn=turn, focus=focus)
        recall_summary.attach(out)
    return out, cuts


def entry_of(packet: dict, name: str) -> dict:
    return next(entry for entry in packet["records"]["entries"] if entry["collection"]["title"] == COLLECTIONS[name]["title"])


def query(root, entry: dict) -> list[dict]:
    """The rows of the entry's call, run as the agent runs it, with the arguments that its sentence spells."""
    call = ast.parse(re.search(r"record_memory\(.*\)(?=\.)", entry["summary"])[0], mode="eval").body
    asked = {each.arg: ast.literal_eval(each.value) for each in call.keywords}
    with request_scope(owner_principal()), preview_store(root, SERVED["handle"]):
        return commands.op_record_memory(root, **asked)["rows"]


@check()
def the_entry_says_what_matched_and_that_nobody_judged_it(world, _patch):
    packet, cuts = recalled(world, CABLE)
    entry = entry_of(packet, "gear")
    assert entry["reached_by"] == records_digest.WORDS and entry["matched"] == {"rows": 3, "words": ["zorblex", "cable"]}
    assert "3 rows of Workshop gear hold words of this message (zorblex, cable)" in entry["summary"]
    assert "They were not checked for relevance." in entry["summary"]
    # "They" and "them" mean the rows of the first sentence, so the sentence on other rows comes after all of these.
    assert entry["summary"].endswith(". Any other rows of this list were not read or counted.")
    # The collection holds more rows than these, so nothing may read the entry as the whole collection.
    assert entry["truncated"] is True and entry["total"] is None
    assert cuts == [], "words inside rows never give the records_query step"


@check()
def the_summary_names_the_collection_when_a_row_is_all_that_was_found(world, _patch):
    packet, _cuts = recalled(world, CABLE)
    assert packet["user_summary"].startswith("Memory found rows in Workshop gear that hold words of this message.")
    assert "Nothing in the part of memory" not in packet["user_summary"]


@check()
def the_matching_value_is_shown_with_its_field(world, _patch):
    packet, _cuts = recalled(world, "what did I pay for the Halvard?")
    row, = entry_of(packet, "gear")["rows"]
    assert row["key"] == "Bench lamp" and row["values"]["model"] == "Halvard L2" and next(iter(row["values"])) == "model"


@check(CABLE, "what did I pay for the Halvard?", "空調機はどこ", "où est mon cafe")
def the_call_returns_every_matching_row(world, _patch, turn):
    packet, _cuts = recalled(world, turn)
    entry = entry_of(packet, "gear")
    names = [row["item"] for row in query(world, entry)]
    assert sorted(names) == sorted(row["key"] for row in entry["rows"]), entry["summary"]


@check()
def every_part_of_a_key_is_in_the_call(world, _patch):
    # Two hundred rows share the maker, so a call by the maker alone would show a page without the row that was found.
    packet, _cuts = recalled(world, "where is the quandrel?")
    entry = entry_of(packet, "spares")
    assert "Read them whole with" in entry["summary"]
    assert [row["label"] for row in query(world, entry)] == ["Quandrel strap"], entry["summary"]


@check()
def a_row_that_lacks_a_part_of_its_key_is_served_with_a_call_that_returns_it(world, _patch):
    packet, _cuts = recalled(world, "where is the nullvexa?")
    entry = entry_of(packet, "straps")
    assert "Nullvexa strap" in [row.get("label") for row in query(world, entry)], entry["summary"]
    assert "Read them, perhaps among others, page by page with" in entry["summary"]
    beside, _cuts = recalled(world, "tool loans: where is the nullvexa?", reached("loans"))
    entry = entry_of(beside, "straps")
    assert entry_of(beside, "loans")["rows"] and entry["matched"]["rows"] == 1, entry
    # A row that only lacks room was read, so nothing may say that it was not checked.
    assert not any("were not checked" in limit for limit in beside.get("limits", ()))
    assert entry.get("rows") or "this reply does not show them" in beside["user_summary"], beside["user_summary"]


@check((), ("loans",), ("loans", "gear"))
def rows_that_lack_room_are_never_called_unchecked_or_absent(world, monkeypatch, leads):
    settings = records_digest.settings_for
    without_rows = 0
    for room in range(150, 1450, 100):
        monkeypatch.setattr(records_digest, "settings_for", lambda root, room=room: replace(settings(root), max_chars=room))
        found = [reached(name, *(("partial", ("lexical_partial",)) if name == "gear" else ())) for name in leads]
        packet, _cuts = recalled(world, "tool loans: " * bool(leads) + CABLE, *found)
        said = packet["user_summary"]
        assert not any("were not checked" in limit for limit in packet.get("limits", ())), (room, packet["limits"])
        assert "Nothing in the part of memory" not in said, (room, said)
        for entry in packet.get("records", {}).get("entries", []):
            if entry["collection"]["title"] == COLLECTIONS["gear"]["title"] and not entry.get("rows"):
                without_rows += 1
                assert entry["matched"]["rows"] == 3, (room, entry)
                assert "hold words of this message did not fit this reply. Read them whole with" in entry["summary"], (room, entry)
    assert without_rows, "no room here left the rows out"


@check("where is the quandrel?", "is there a tamsin at the back?")
def a_row_says_how_many_of_its_fields_are_left_out(world, _patch, turn):
    # The second turn finds the row by a field that the row would not show otherwise. It takes another field's place.
    entry = entry_of(recalled(world, turn)[0], "spares")
    row, = entry["rows"]
    fields = len(COLLECTIONS["spares"]["fields"]) - len(COLLECTIONS["spares"]["key"])
    assert len(row["values"]) < fields and entry.get("left_out", {}).get("fields") == fields - len(row["values"]), entry


@check()
def a_row_is_shown_beside_sums_that_stand_above(world, monkeypatch):
    monkeypatch.setattr(records_digest, "_served_ids", lambda packet: frozenset({identity("gear")}))
    packet, cuts = recalled(world, CABLE)
    assert entry_of(packet, "gear")["rows"] and "this reply does not show them" not in packet["user_summary"]
    named, cuts = recalled(world, "workshop gear: " + CABLE, reached("gear"))
    entry = entry_of(named, "gear")
    assert entry["matched"]["rows"] == 3 and not cuts, "the sums above answer for the collection"
    assert "Its sums are served in subject_records above." in entry["summary"]
    # The sums counted every row, whichever way the turn reached the list.
    assert all("were not read or counted" not in each["summary"] for each in (entry, entry_of(packet, "gear"))), (entry, packet)


@check()
def rows_that_may_not_be_shown_are_never_called_missing(world, monkeypatch):
    monkeypatch.setattr(records_rows, "_key_parts", lambda session, lookup: None)
    packet, _cuts = recalled(world, CABLE)
    assert packet["user_summary"].startswith("Memory found rows in Workshop gear") and "this reply does not show them" in packet["user_summary"]
    # Without a filter the call returns the whole collection, whose first page need not hold a row that was found.
    assert "Read the collection page by page with" in entry_of(packet, "gear")["summary"]


@check()
def a_named_collection_puts_the_matching_row_first_and_keeps_its_own_call(world, _patch):
    turn = "tool loans: who has the tile cutter?"
    packet, cuts = recalled(world, turn, reached("loans"))
    plain, plain_cuts = recalled(world, "tool loans", reached("loans"))
    entry = entry_of(packet, "loans")
    assert "Tile cutter" in entry["rows"][0]["key"] and entry["reached_by"] == "exact_alias"
    assert "then the newest by borrowed_on" in entry["summary"]
    assert [cut.arguments for cut in cuts] == [cut.arguments for cut in plain_cuts] and cuts


@check()
def a_row_that_changed_after_it_was_indexed_is_not_served(world, monkeypatch):
    from evermatter.query_engine import runtime

    whole = runtime.ReadSession.lookup_values
    monkeypatch.setattr(runtime.ReadSession, "lookup_values", lambda self, *args: {
        name: "Changed" if name in ("item", "model") else value for name, value in whole(self, *args).items()})
    packet, _cuts = recalled(world, CABLE)
    assert "records" not in packet and packet["user_summary"].startswith("Nothing in the part of memory")
    weak, _cuts = recalled(world, CABLE, reached("gear", "partial", ("lexical_partial",)))
    entry = entry_of(weak, "gear")
    assert entry["state"] == "header" and entry["reached_by"] == "partial", "the weak route stands as without the words"
    # Rows that no longer hold the words are never said to hold them, and the lookup counts as unfinished.
    assert "Records hold" not in str(packet) and recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]


def state_of(**changes):
    """`offered` with the given fields of its answer replaced."""
    from dataclasses import replace

    return lambda *args, **kwargs: replace(INDEXED(*args, **kwargs), **changes)


@check({"behind": ("x",)}, {"cut": True})
def a_lookup_that_was_not_done_in_full_says_so(world, monkeypatch, changes):
    asked = []
    monkeypatch.setattr(record_word_index, "offered", state_of(**changes))
    monkeypatch.setattr(record_word_index, "request_pass", asked.append)
    packet, _cuts = recalled(world, CABLE)
    # Only an index that is behind gets a pass: a pass cannot help a lookup that was cut short.
    assert asked == ([world] if "behind" in changes else [])
    assert recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]
    assert packet["user_summary"].startswith("Memory found rows in Workshop gear")


COMMON = {("bracket",): "do i have a bracket?", ("coupling", "hose"): "is there a coupling for the hose?"}


def names_unshown(packet: dict, words: tuple[str, ...]) -> bool:
    """Whether `limits` names these words, and no others, of rows that the reply does not show, with the query."""
    limits = [limit for limit in packet.get("limits", ()) if limit.startswith("Records hold ")]
    return packet["generation"].get("record_words_unshown") == list(words) and len(limits) == 1 and (
        tuple(re.findall('"([^"]+)"', limits[0])) == words
        and "in rows that this reply does not show: before saying that something is not recorded, use query_records on every list that may hold it" in limits[0])


def says(packet: dict, sentence: str) -> bool:
    """Whether the summary and `limits` both say it, up to the call."""
    return sentence in packet["user_summary"] and any(limit.startswith(sentence) for limit in packet["limits"])


@check()
def a_word_is_named_with_its_own_list_and_the_query_finds_its_rows(world, _patch):
    one = recalled(world, "do i have a bracket?")[0]
    assert says(one, 'Records hold "bracket" in Workshop gear, and perhaps in further lists, in rows that this reply'), one
    # The words stand in different lists, so each has its own.
    two = recalled(world, "a bracket for the coupling")[0]
    assert says(two, 'Records hold "bracket" in Workshop gear, and "coupling" in Hose drawer, and perhaps in further lists, '
                     'in rows that this reply'), two
    left_out = recalled(world, "zorblex halvard, harbor, and the tile cutter of quillon")[0]
    limit = next(limit for limit in left_out["limits"] if limit.startswith("Records hold"))
    assert limit.startswith('Records hold "harbor" in Books, and perhaps in further lists, in rows'), limit
    # The call that the sentence describes, for the list by its name, with the filter on a field that no index declares.
    assert "op icontains, value the word or its start" in limit
    with request_scope(owner_principal()), preview_store(world, SERVED["handle"]):
        found = commands.op_record_memory(world, action="query", collection="Books",
                                          filters=[{"column": "title", "op": "icontains", "value": "harbor"}])["rows"]
    assert [row["title"] for row in found] == ["The Glass Harbor"], found


@check()
def a_list_that_the_reader_may_not_see_is_never_named(world, monkeypatch):
    turn, manifest = "zorblex halvard, harbor, and the tile cutter of quillon", runtime.ReadSession._manifest

    def refusing(session, collection_id, **kwargs):
        if collection_id == identity("books"):
            raise QueryError("COLLECTION_NOT_FOUND")
        return manifest(session, collection_id, **kwargs)

    monkeypatch.setattr(runtime.ReadSession, "_manifest", refusing)
    packet, _cuts = recalled(world, turn)
    assert "Books" not in json.dumps(packet) and names_unshown(packet, ("harbor",)), packet


@check()
def a_word_without_a_list_stands_apart_from_those_with_one(world, monkeypatch):
    monkeypatch.setattr(records_digest, "LIST_CHARACTERS", len("Hose drawer"))
    packet, _cuts = recalled(world, "a bracket for the coupling")
    assert says(packet, 'Records hold "coupling" in Hose drawer, and perhaps in further lists, and also "bracket" (lists not named), '
                        'in rows that this reply'), packet


@check()
def a_list_that_cannot_be_named_leaves_the_word(world, monkeypatch):
    def late(*_args, **_kwargs):
        raise QueryError("QUERY_TIMEOUT", "the time is up")

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", late)
    assert names_unshown(recalled(world, "do i have a bracket?")[0], ("bracket",))
    monkeypatch.undo()
    monkeypatch.setattr(records_digest, "LIST_CHARACTERS", 5)
    packet, _cuts = recalled(world, "do i have a bracket?")
    assert says(packet, 'Records hold "bracket" in rows that this reply does not show'), packet


@check()
def a_packet_of_an_unexpected_shape_never_raises(world, monkeypatch):
    packet, _cuts = recalled(world, "do i have a bracket?", generation=None)
    assert names_unshown(packet, ("bracket",)) and packet["generation"]["record_words"] in ("complete", "uncovered")
    monkeypatch.setattr(records_digest, "_nameable", lambda _words: 1 / 0)
    assert recalled(world, "do i have a bracket?")[0]["user_summary"]


@check(*COMMON.items())
def a_word_that_too_many_rows_hold_is_named_and_never_denied(world, _patch, asked):
    words, turn = asked
    packet, cuts = recalled(world, turn)
    assert "records" not in packet and not cuts and names_unshown(packet, words), packet
    assert packet["user_summary"].startswith("Records hold") and "Nothing in the part of memory" not in packet["user_summary"]
    assert all(f'"{word}"' in packet["user_summary"] for word in words)
    # A list that another route reached is no answer to the word either, whether its rows are shown or not.
    for route in ((), ("partial", ("lexical_partial",))):
        beside, _cuts = recalled(world, "tool loans: " + turn, reached("loans", *route))
        assert entry_of(beside, "loans") and names_unshown(beside, words) and "Nothing in" not in beside["user_summary"], route


@check()
def a_word_that_too_many_rows_hold_is_named_beside_what_was_found(world, _patch):
    packet, _cuts = recalled(world, CABLE + " or a bracket")
    assert names_unshown(packet, ("bracket",)) and packet["user_summary"].startswith("Memory found rows in Workshop gear")
    # Everything was searched, so the summary names the word and does not say that something was not searched.
    assert '. Records hold "bracket" in Workshop gear, and perhaps in further lists, in rows that' in packet["user_summary"] and "could not search" not in packet["user_summary"]
    # A served row that holds the word is an answer to it.
    paired = recalled(world, "where is the quandrel? acme quandrel")[0]
    assert "record_words_unshown" not in paired["generation"], paired["generation"]


@check()
def a_word_in_shown_and_unshown_rows_of_one_list_is_not_denied(world, _patch):
    # Too many rows hold each word to pick from. Every shown row of the list that the turn names holds one of them.
    packet, _cuts = recalled(world, "hose drawer: is there a coupling for the hose?", reached("parts"))
    rows = entry_of(packet, "parts")["rows"]
    assert rows and all("coupling" in row["key"] or "hose" in row["key"] for row in rows), rows
    said = packet["user_summary"] + " ".join(packet["limits"])
    assert names_unshown(packet, ("hose", "coupling")) and "in rows that this reply does not show" in said and "shows no row" not in said, said
    assert "could not search" not in packet["user_summary"] and "Nothing in" not in packet["user_summary"], (said, packet["generation"])


@check()
def a_word_that_too_many_rows_hold_is_named_however_the_recall_ended(world, monkeypatch):
    words, turn = ("bracket",), "do i have a bracket?"
    out_of_time, _cuts = recalled(world, turn, request_budget={"skipped": ["working_set.positions"], "truncated": []})
    assert names_unshown(out_of_time, words) and "found no lead" not in out_of_time.get("next_action", {}).get("say", "")
    assert "Nothing in" not in out_of_time["user_summary"]
    assert "Nothing in" not in recalled(world, turn, missing=[{"role": "records", "reason": "budget"}])[0]["user_summary"]
    for changes in ({"behind": ("x",)}, {"cut": True}, {"uncovered": {"x": record_word_index.TOO_MANY_ROWS}}):
        with monkeypatch.context() as patch:
            patch.setattr(record_word_index, "offered", state_of(**changes))
            patch.setattr(record_word_index, "request_pass", lambda _root: None)
            packet, _cuts = recalled(world, turn)
        assert names_unshown(packet, words) and recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"], changes
        assert packet["user_summary"].startswith("Records hold"), changes
    settings = records_digest.settings_for
    monkeypatch.setattr(records_digest, "settings_for", lambda root: replace(settings(root), max_chars=100))
    assert names_unshown(recalled(world, "tool loans: " + turn, reached("loans"))[0], words)
    # A reply that is cut to its room keeps this limit.
    assert not recall_summary._LIMIT_WORDS_UNSHOWN.startswith(recall_fit._INCOMPLETE_ROWS)


@check()
def a_word_of_a_list_that_was_left_out_is_named(world, _patch):
    # The words reach three lists, and a reply shows two of them.
    packet, _cuts = recalled(world, "zorblex halvard, harbor, and the tile cutter of quillon")
    titles = [entry["collection"]["title"] for entry in packet["records"]["entries"]]
    assert len(titles) == 2 and "Books" not in titles and names_unshown(packet, ("harbor",)), packet


@check()
def more_words_than_a_limit_names_are_said_to_exist(world, monkeypatch):
    turn = "is there a bracket, a coupling or a hose?"
    for sentence in (recalled(world, turn)[0]["user_summary"], " ".join(recalled(world, turn)[0]["limits"])):
        assert ('Records hold "bracket" in Workshop gear, and "coupling" in Hose drawer, and perhaps in further lists, '
                'and also more words of this message (lists not named), in rows that this reply does not show') in sentence, sentence
    # A word too long to name takes no room, and is still said to exist.
    monkeypatch.setattr(records_digest, "NAMED_CHARACTERS", 6)
    packet = recalled(world, "do i have a bracket?")[0]
    assert "Records hold words of this message in rows that this reply does not show" in packet["user_summary"], packet


@check()
def an_entry_reached_by_words_is_not_the_whole_list(world, monkeypatch):
    others = "Any other rows of this list were not read or counted."
    assert others in entry_of(recalled(world, CABLE)[0], "gear")["summary"]
    # A list that the turn names is read by date too, so its lead counts it or says that the total is not known.
    entry = entry_of(recalled(world, "tool loans: who has the tile cutter?", reached("loans"))[0], "loans")
    assert re.search(r"Showing \d+ of \d+ rows of", entry["summary"]) and others not in entry["summary"]
    # Without a usable date only the matching rows can be shown.
    named = entry_of(recalled(world, "workshop gear: " + CABLE, reached("gear"))[0], "gear")
    assert others in named["summary"] or re.search(r"Showing \d+ (rows of more than|of) \d+", named["summary"]), named["summary"]


@check()
def a_collection_that_the_store_lacks_is_left_out_alone(world, monkeypatch):
    def with_a_lost_one(*args, **kwargs):
        offer = INDEXED(*args, **kwargs)
        lost = [replace(row, collection=identity("lost")) for row in offer.rows if row.collection == identity("gear")][:1]
        return replace(offer, rows=(*offer.rows, *lost))

    monkeypatch.setattr(record_word_index, "offered", with_a_lost_one)
    monkeypatch.setattr(record_word_index, "request_pass", lambda _root: None)
    turn = "what did I pay for the Halvard?"
    for leads in ((), (reached("loans"),)):
        packet, _cuts = recalled(world, "tool loans: " * bool(leads) + turn, *leads)
        titles = [entry["collection"]["title"] for entry in packet["records"]["entries"]]
        assert titles == [COLLECTIONS[name]["title"] for name in (("loans", "gear") if leads else ("gear",))], packet
        assert packet["generation"]["record_words"] == record_word_recall.INCOMPLETE
        assert recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]


@check()
def rows_that_were_found_but_not_read_in_time_are_never_called_missing(world, monkeypatch):
    def late(*_args, **_kwargs):
        raise QueryError("QUERY_TIMEOUT", "the time is up")

    monkeypatch.setattr(records_rows, "read_matching", late)
    packet, _cuts = recalled(world, CABLE)
    entry = entry_of(packet, "gear")
    assert entry["state"] == "unavailable" and "ran out of time" in entry["summary"] and "rows" not in entry
    assert packet["user_summary"].startswith("Memory found rows in Workshop gear") and "this reply does not show them" in packet["user_summary"]
    assert names_unshown(packet, ("zorblex", "cable"))


@check()
def unread_page_counts_and_a_message_that_is_too_long_say_so(world, monkeypatch):
    long = " ".join(f"word{chr(97 + n // 26)}{chr(97 + n % 26)}" for n in range(70)) + " zorblex"
    packet, _cuts = recalled(world, long)
    assert "records" not in packet and recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]
    packet, _cuts = recalled(world, long, focus="zorblex cable")
    assert "records" in packet and recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]
    monkeypatch.setattr(record_word_recall, "_uncommon", lambda *_args: None)
    packet, _cuts = recalled(world, CABLE)
    assert "records" not in packet and recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]


@check()
def a_collection_that_is_never_covered_is_named_only_when_nothing_was_found(world, monkeypatch):
    monkeypatch.setattr(record_word_index, "offered", state_of(uncovered={"x": record_word_index.TOO_MANY_ROWS}))
    assert recall_summary._LIMIT_WORDS_UNCHECKED not in recalled(world, CABLE)[0].get("limits", [])
    assert recall_summary._LIMIT_WORDS_UNCHECKED in recalled(world, "where is the wobblefrange")[0]["limits"]
    # A collection without a text field has nothing that words could find.
    monkeypatch.setattr(record_word_index, "offered", state_of(uncovered={"x": record_word_index.NO_FIELD}))
    monkeypatch.setattr(record_word_recall, "keeps_file_collections", lambda _root: False)
    assert recall_summary._LIMIT_WORDS_UNCHECKED not in recalled(world, "where is the wobblefrange")[0].get("limits", [])


@check()
def a_restricted_caller_gets_the_reply_without_the_lookup(world, monkeypatch):
    monkeypatch.setattr(records_rows, "edits_whole", lambda _root: False)
    monkeypatch.setattr(record_word_index, "offered", lambda *_args, **_kwargs: pytest.fail("the index was read"))
    packet, _cuts = recalled(world, CABLE)
    assert "records" not in packet and "generation" not in packet
    named, _cuts = recalled(world, CABLE, reached("loans"))
    assert "matched" not in entry_of(named, "loans") and "generation" not in named


@check((CABLE,), ("tool loans", reached("loans")))
def the_setting_off_gives_the_reply_without_the_lookup(world, monkeypatch, asked):
    # Nothing is read for the words either: no index, no count of pages, no list of the file collections.
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    for module, name in ((record_word_recall, "find"), (record_word_recall, "keeps_file_collections"),
                         (record_word_index, "offered"), (records_rows, "read_matching")):
        monkeypatch.setattr(module, name, lambda *_args, _name=name, **_kwargs: pytest.fail(f"{_name} was called"))
    packet, _cuts = recalled(world, *asked)
    assert "generation" not in packet and "words of this message" not in str(packet)
    assert all("matched" not in entry for entry in packet.get("records", {}).get("entries", []))


@pytest.mark.parametrize("generation, said", [
    ({}, recall_summary._SUMMARY_NONE),
    ({"record_words": record_word_recall.COMPLETE}, recall_summary._SUMMARY_RECORDS_WITHOUT_ROOM)])
def test_records_without_room_change_the_summary_only_after_the_lookup(generation, said):
    packet = {"budget": {"limit_chars": 6000, "used_chars": 0}, "missing": [{"role": "records", "reason": "budget"}],
              "generation": generation}
    with request_scope(owner_principal()):
        recall_summary.attach(packet)
    assert packet["user_summary"].startswith(said)


@check()
def an_empty_turn_looks_nothing_up(world, monkeypatch):
    monkeypatch.setattr(record_word_index, "offered", lambda *_args, **_kwargs: pytest.fail("the index was read"))
    packet, _cuts = recalled(world, " ")
    assert "records" not in packet and "generation" not in packet


@check()
def a_recall_that_ran_out_of_time_says_so_and_not_that_it_found_nothing(world, _patch):
    cut = {"request_budget": {"skipped": ["working_set.positions"], "truncated": []}}
    packet, _cuts = recalled(world, CABLE, **cut)
    assert packet["user_summary"].startswith(f"{recall_summary._LIMIT_OUT_OF_TIME} Memory found rows in Workshop gear"), packet
    say = packet.get("next_action", {}).get("say", "")
    assert "found no lead" not in say


@pytest.mark.parametrize("words", [False, True])
def test_no_limit_on_what_was_not_looked_up_is_dropped_without_a_word(words):
    """`limits` holds four sentences. Every combination of causes is tried, with the lookup and without it."""
    item = {"title": "Tool loans", "collection_profile": "records", "kind": "collection"}
    plan = {"title": "Garden plan", "collection_profile": "planning", "kind": "collection"}
    causes = {
        "out_of_time": (recall_summary._LIMIT_OUT_OF_TIME, {"request_budget": {"skipped": ["working_set.positions"], "truncated": []}}),
        "unavailable": ("Part of memory could not be read", {"positions": {"state": "unavailable"}}),
        "rules_off": (recall_summary._LIMIT_RULES_OFF,
                      {"standing_rules": {"state": "unavailable", "reason": sorted(recall_summary._RULES_OFF)[0]}}),
        "profiles_unread": (recall_summary._LIMIT_PROFILES_UNREAD, {"domain_profiles": {"state": "ready", "selection": "none"}}),
        "collections_unavailable": (recall_summary._LIMIT_COLLECTIONS_UNAVAILABLE, {"skills": {"state": "unavailable"}}),
        "stale": (recall_summary._LIMIT_STALE, {"map": {"stale": True}}),
        "collections_reached": ("Records were not searched", {}), "planning_reached": ("Planning items were not read for Garden plan", {}),
        "words_unshown": ("Records hold", {}), "words_unchecked": ("Words inside some Records were not checked", {}),
    }
    if not words:
        del causes["words_unshown"], causes["words_unchecked"]
    dropped = 0
    for chosen in range(2 ** len(causes)):
        names = [name for at, name in enumerate(causes) if chosen >> at & 1]
        packet = {"turn_slice": {"items": [item] * ("collections_reached" in names) + [plan] * ("planning_reached" in names)},
                  "generation": {}}
        for name in names:
            packet |= causes[name][1]
        if words:
            packet["generation"]["record_words"] = (
                record_word_recall.INCOMPLETE if "words_unchecked" in names else record_word_recall.COMPLETE)
        if "words_unshown" in names:
            packet["generation"]["record_words_unshown"] = ["bracket"]
        with request_scope(owner_principal()):
            fired, limits = recall_summary._limits(packet)
        assert (fired - {"incomplete_records"}, len(limits) <= recall_summary._LIMIT_CAP) == (set(names), True)
        unsaid = {name for name in names if not any(causes[name][0] in limit for limit in limits)}
        dropped += bool(unsaid)
        assert not unsaid & {"words_unchecked", "words_unshown", "stale", "collections_reached"}, names
        assert bool(unsaid and words) == any(recall_summary._ALSO_UNCHECKED in limit for limit in limits), names
    assert dropped, "no combination reached the cap"


def test_an_unfinished_move_does_not_deny_the_rows():
    packet = {"budget": {"limit_chars": 6000, "used_chars": 0}}
    with request_scope(owner_principal()):
        read_next_action.attach_unfinished(packet)
        said = packet.get("next_action", {}).get("say", "Recall did not finish searching")
    assert said.startswith("Recall did not finish searching") and "found no lead" not in said


@check()
def a_failure_of_the_lookup_leaves_the_rest_of_the_block(world, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("damaged")

    monkeypatch.setattr(record_word_index, "offered", broken)
    packet, _cuts = recalled(world, "tool loans", reached("loans"))
    assert entry_of(packet, "loans")["rows"] and packet["generation"]["record_words"] == record_word_recall.INCOMPLETE


def test_every_statement_about_the_reply(world, store, monkeypatch):  # noqa: F811
    monkeypatch.setitem(SERVED, "handle", store.handle)
    faults = []
    for function, case in CHECKS:
        with pytest.MonkeyPatch.context() as patch:
            try:
                function(world, patch, *case)
            except (AssertionError, pytest.fail.Exception) as error:
                faults.append(f"- {function.__name__}{case or ''}: {str(error)[:900]}")
    assert not faults, f"{len(faults)} of {len(CHECKS)} statements:\n" + "\n".join(faults)


#: What the random turns must have reached at least once: words, lists and rows that are named, counted or cut.
KINDS = ("more words of this message", "Records hold", '"matched"', recall_fit._LIMIT_ROWS, "perhaps in further lists", "(lists not named)")
#: What would make the named lists, or the words, read as all that there are.
CLOSED = re.compile("(that|this|each|these|the|both) lists?|more lists|only in", re.IGNORECASE)
NAMES = [f"{start}{end}" for start in ("kelv", "zorm", "haldr", "mirt") for end in ("ono", "adan", "esk", "ulix")]
#: A value of more words than this is a remark. Its words find no row alone, which the design lists as a known limit.
LABEL_WORDS = 4


def random_lists(pick: random.Random) -> dict[str, dict]:
    """Lists of invented names: some words stand in one row, some in many rows or lists, and some in remarks only."""
    # Most lists use few of the names, so that many a name stands in no more lists than the bound allows.
    odds = (*[0] * pick.choice((2, 8)), 1, 6)
    lists = {}
    for at in range(8):
        weights = [pick.choice(odds) for _ in NAMES[:-1]] + [0]
        weights[pick.randrange(len(NAMES) - 1)] += 1
        rows = []
        for number in range(pick.choice((1, 2, 6, 40, 70))):
            row = {"item": " ".join((*pick.choices(NAMES, weights, k=pick.randint(1, 2)), str(number))),
                   "model": " ".join(pick.choices(NAMES, weights, k=pick.randint(1, 3)))}
            if pick.random() < 0.3:
                row["notes"] = " ".join(pick.choices(NAMES, k=pick.randint(5, 8)))
            rows.append(row | ({"day": f"2026-{number % 12 + 1:02}-{number % 28 + 1:02}"} if at % 2 else {}))
        lists[f"random-{at}"] = {
            "title": f"Random list {at}", "key": ["item"], "rows": rows, **({"order": "day"} if at % 2 else {}),
            "fields": {"item": "string", "model": "string", "notes": "string", **({"day": "date"} if at % 2 else {})}}
    return lists


def unsaid_or_false(reply: dict, lists: dict[str, dict], asked: list[str], uncommon: set[str]) -> list[str]:
    """What the reply keeps silent or says wrongly of the asked words, judged by the plain rows and not by the index."""
    holding = {word: {(spec["title"], row["item"]) for spec in lists.values() for row in spec["rows"]
                      if any(word in value.split() for value in row.values())} for word in asked}
    labelled = {word for word in asked if any(word in value.split() and len(value.split()) <= LABEL_WORDS
                                              for spec in lists.values() for row in spec["rows"] for value in row.values())}
    entries = (reply.get("records") or {}).get("entries", [])
    shown = {(entry["collection"]["title"], row["key"]) for entry in entries for row in entry.get("rows", ())}
    entry_words = {word for entry in entries for word in entry.get("matched", {}).get("words", ())}
    limits = [limit for limit in reply.get("limits", ()) if limit.startswith("Records hold")]
    named = {word for limit in limits for word in re.findall('"([^"]+)"', limit)}
    # A reply that was cut to its size says with this sentence that it dropped whole entries.
    more = any("words of this message" in limit for limit in limits) or recall_fit._LIMIT_ROWS in reply.get("limits", ())
    faults = [f"{word} is held and not said" for word in asked if word in labelled & uncommon and not (
        more or word in named | entry_words or holding[word] & shown)]
    faults += [f"{word} is named and every row with it is shown, or none holds it" for word in named if holding.get(word, set()) <= shown]
    for limit in limits:
        for word, titles in re.findall(r'"([^"]+)" in ((?:Random list \d+(?:, (?!and)| and (?!"))?)+)', limit):
            for title in re.findall(r"Random list \d+", titles):
                if not {place for place in holding[word] if place[0] == title} - shown:
                    faults.append(f"{word} is named in {title}, which holds no row of it that is not shown")
            unnamed = {title for title, _item in holding[word] - shown} - {*re.findall(r"Random list \d+", titles)}
            if unnamed and not re.search("(further|more) lists", limit):
                faults.append(f"{word} stands in {sorted(unnamed)} too, and the reply does not say so: {limit}")
    # Named lists are examples. Nothing may say or suggest that they are all.
    for text in (*limits, *re.findall("Records hold .*?limits says how", reply["user_summary"])):
        if CLOSED.search(text) or ("Random list" in text) != ("perhaps in further lists" in text):
            faults.append(f"this reads as if no further list held the word: {text}")
    for entry in entries:
        for word in entry.get("matched", {}).get("words", ()):
            if not any(title == entry["collection"]["title"] for title, _item in holding[word]):
                faults.append(f"{word} is in no row of {entry['collection']['title']}")
    if labelled & uncommon and reply["user_summary"].startswith("Nothing in the part of memory"):
        faults.append("the summary denies every word")
    if sum("query_records" in limit for limit in limits) != len(limits) or len(limits) > 1:
        faults.append("the limits do not give the call once")
    return faults


def lost_to_names(packet: dict, rooms) -> list[str]:
    """What the names of lists cost a reply, and where they are missing although they fit beside all the rest."""
    faults, replies = [], []
    for names in (True, False):
        # A second limit, which a reply that is cut to its shortest form drops.
        reply = json.loads(json.dumps(packet)) | {"map": {"stale": True}}
        if not names:
            reply["generation"].pop("record_words_unshown_in", None)
        recall_summary.attach(reply)
        replies.append(reply)
    listed, unlisted = (next(limit for limit in reply["limits"] if limit.startswith("Records hold")) for reply in replies)
    for room in rooms:
        named, bare = (recall_fit.fit(reply, {}, room) for reply in replies)
        if bare and not named:
            faults.append(f"room {room}: the reply fits only without the names of the lists")
        elif bare:
            lost = [limit for limit in bare.reply["limits"] if not limit.startswith("Records hold") and limit not in named.reply["limits"]]
            faults += [f"room {room}: the names of the lists cost the reply {each}" for each in (*lost, *{*named.cut} - {*bare.cut})]
            if listed not in named.reply["limits"] and recall_fit.text_chars(bare.reply) + len(listed) - len(unlisted) <= room:
                faults.append(f"room {room}: the names of the lists fit and are missing")
    return faults


def test_named_lists_are_examples_when_further_lists_hold_the_word(store, monkeypatch):  # noqa: F811
    """One word in lists that the turn names, that words reach and that nothing serves, whichever of them can be read."""
    lists = {f"random-{at}": {"title": f"Random list {at}", "key": ["item"], "fields": {"item": "string"},
                              "rows": [{"item": name} for name in names]}
             for at, names in enumerate((["kelvono a", "kelvono b", "zormesk c", "zormesk d"],) * 2 + (["zormesk a", "mirtono b"],) * 2
                                        + (["zormesk a"], ["zormesk a", "haldrono b"]))}
    root = filled(store, monkeypatch, lists)
    settings, reading, faults, texts = records_digest.settings_for, records_rows.read_matching, [], set()
    # The first turn is shown two lists for another word, whose rows with "zormesk" are not shown, and four lists hold it too.
    turns = {"kelvono zormesk": (), "kelvono mirtono": ("random-0", "random-1"), "zormesk": (), "haldrono mirtono zormesk": tuple(lists)}
    for (turn, named), listed, kept in itertools.product(turns.items(), (1, 2, 3, 6), range(len(lists) + 1)):
        asked, failing = turn.split(), {identity(name) for name in [*lists][kept:]}

        def read(session, collection_id, *args, _failing=failing, **kwargs):
            if collection_id in _failing:
                raise QueryError("QUERY_TIMEOUT", "the time is up")
            return reading(session, collection_id, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(records_digest, "settings_for", lambda path, _listed=listed: replace(settings(path), max_collections=_listed))
            patch.setattr(records_rows, "read_matching", read)
            patch.setattr(record_word_recall, "_uncommon", lambda _root, stems, _seconds: frozenset(stems))
            packet, _cuts = recalled(root, turn, *(reached(name, collections=lists) for name in named))
        faults += [f"- {turn}, {listed} listed, {kept} read: {fault}" for fault in unsaid_or_false(packet, lists, asked, {*NAMES})]
        texts |= {limit for limit in packet.get("limits", ()) if "Random list" in limit}
    assert texts and not faults, f"{len(faults)} faults:\n" + "\n".join(faults[:12])


@pytest.mark.parametrize("seed", range(3))
def test_every_word_that_rows_hold_is_shown_named_or_counted(store, monkeypatch, seed):  # noqa: F811
    """Random turns over random lists, with small rooms, reads that fail and replies that are cut to their size."""
    pick = random.Random(seed)
    lists = random_lists(pick)
    root = filled(store, monkeypatch, lists)
    settings, reading, faults, kinds = records_digest.settings_for, records_rows.read_matching, [], set()
    for number in range(150):
        asked = pick.sample(NAMES, pick.randint(1, 8))
        named = pick.sample(sorted(lists), pick.choice((0, 0, 1, 2, 4)))
        uncommon = {word for word in NAMES if pick.random() < 0.85}
        failing = {identity(name) for name in lists if pick.random() < 0.1}
        rooms = {"max_chars": pick.choice((60, 700, 1500, 4000, 9000)), "max_collections": pick.choice((1, 3, 6))}

        def read(session, collection_id, *args, _failing=failing, **kwargs):
            if collection_id in _failing:
                raise QueryError("QUERY_TIMEOUT", "the time is up")
            return reading(session, collection_id, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(records_digest, "settings_for", lambda path, _rooms=rooms: replace(settings(path), **_rooms))
            patch.setattr(records_rows, "read_matching", read)
            patch.setattr(record_word_recall, "_uncommon", lambda _root, stems, _seconds, _few=uncommon: _few & {*stems})
            packet, _cuts = recalled(root, " ".join(asked), *(
                reached(name, *pick.choice(((), ("partial", ("lexical_partial",)))), collections=lists) for name in named))
            with request_scope(owner_principal()):
                room = pick.choice((1200, 2000, 3500))
                cut = recall_fit.fit(packet, {}, room)
                lost = lost_to_names(packet, range(900, 3600, 90)) if "record_words_unshown_in" in packet["generation"] else ()
        faults += [f"- seed {seed} turn {number}: {fault}" for fault in lost]

        for reply in (packet, *((cut.reply,) if cut else ())):
            found = unsaid_or_false(reply, lists, asked, uncommon)
            faults += [f"- seed {seed} turn {number} ({' '.join(asked)}): {fault}" for fault in found]
            said = json.dumps(reply)
            kinds |= {kind for kind in KINDS if kind in said}
            if cut and reply is cut.reply and recall_fit.text_chars(reply) > room:
                faults.append(f"- seed {seed} turn {number}: the reply does not fit its room")
            if packet["generation"].get("record_words_unshown") is not None and not any(
                    limit.startswith("Records hold") for limit in reply["limits"]):
                faults.append(f"- seed {seed} turn {number}: the limit is dropped")
    assert not faults, f"{len(faults)} faults:\n" + "\n".join(faults[:12])
    missing = {*KINDS} - kinds
    assert not missing, f"no turn reached {missing}"


def test_the_call_names_as_many_rows_as_fit_and_says_when_some_are_left_out(world):  # noqa: F811
    from evermatter.record_words import Match, Row, words_of

    with request_scope(owner_principal()), records_digest.open_reads(world) as reads, reads.session(world) as session:
        rows = [row for row, in session.connection.execute(
            "SELECT row_id FROM items WHERE collection_id=? ORDER BY row_id", (identity("gear"),))][-60:]
        words = words_of(["bracket"], frozenset()).words
        found = [Match(Row(identity("gear"), row, 1, ()), ("bracket",)) for row in rows]
        some = records_rows.read_matching(session, identity("gear"), found, words, rows=5).matched
        few = records_rows.read_matching(session, identity("gear"), found[:7], words, rows=5).matched
    assert some.rows == 60 and not some.whole and len("".join(some.where[0]["value"])) <= records_rows.NAMES_CHARS
    assert few.rows == 7 and few.whole and len(few.where[0]["value"]) == 7


def test_a_call_that_can_return_more_than_a_page_says_so():
    def filters(count, **left_out):
        records = [{"maker": f"M{n}", "code": n, **left_out} for n in range(count)]
        return records_rows._filter_of(("maker", "code"), records, more=False)

    assert filters(10)["whole"] and not filters(10)["wide"] and filters(11)["wide"]
    # One maker can stand in any number of rows, so nothing bounds what the call returns.
    lacking = filters(3, code=None)
    assert [each["column"] for each in lacking["where"]] == ["maker"] and lacking["whole"] and lacking["wide"]
    assert filters(3, maker=None, code=None) == {"where": (), "whole": False}


@pytest.mark.parametrize(
    ("route", "where", "whole", "wide", "said"),
    [
        (records_digest.WORDS, True, True, False, "Read them whole with"),
        (records_digest.WORDS, True, True, True, "Read them, perhaps among others, page by page with"),
        (records_digest.WORDS, True, False, False, "Read some of them, not all, whole with"),
        (records_digest.WORDS, True, False, True, "Read some of them, not all, perhaps among others, page by page with"),
        (records_digest.WORDS, False, False, False, "Read the collection page by page with"),
        # The call of a collection that the turn names has no filter.
        ("exact_alias", True, True, False, "Read the collection page by page with"),
    ],
)
def test_an_entry_says_what_its_call_returns_and_whether_one_page_holds_it(route, where, whole, wide, said):
    matched = records_rows.Matched(2, ("strap",), ({"column": "code", "op": "in", "value": ["S1"]},) if where else (), whole, wide)
    item = records_digest._Item(records_digest.Reach(route, "Stock"), records_rows.Read(records_rows.READY, matched=matched), records_rows.READY)
    assert records_digest._how_to_read(item, matched) == said


def test_a_text_field_that_refers_to_another_row_is_not_indexed():
    """A reply never shows such a field, so a match in it could not be explained."""
    def spec(kind, references=None):
        return SimpleNamespace(type=kind, references=references)

    fields = {"item": spec("string"), "maker": spec("string", object()), "price": spec("number")}
    manifest = SimpleNamespace(schema=SimpleNamespace(natural_key=("item",), fields=fields),
                               item_presentation=None, title_lookup=None)
    assert record_word_index.indexable_fields(manifest) == [("item", True)]


def test_a_further_list_is_named_when_the_reply_may_show_the_rows_of_the_first_two(store, monkeypatch):  # noqa: F811
    """The first two lists hold the word in as many rows as the reply shows of them, so neither can be named."""
    def of(title: str, *items: str) -> dict:
        return {"title": title, "key": ["item"], "fields": {"item": "string"}, "rows": [{"item": item} for item in items]}

    shown = ("Zorblex one", "Zorblex two", "Zorblex three")
    lists = {
        "first": of("First shelf", *shown, "Bracket red", "Bracket blue"),
        "second": of("Second shelf", *shown, "Bracket green", "Bracket grey"),
        **{f"further{n}": of(f"Further shelf {n}", f"Bracket {n}") for n in range(5)},
    }
    root = filled(store, monkeypatch, lists)
    whole, asked = runtime.ReadSession.admit_lookup, []

    def counted(session, collection_id, **kwargs):
        asked.append(collection_id)
        return whole(session, collection_id, **kwargs)

    monkeypatch.setattr(runtime.ReadSession, "admit_lookup", counted)
    packet, _cuts = recalled(root, "zorblex or a bracket?")
    entries = {entry["collection"]["title"]: len(entry["rows"]) for entry in packet["records"]["entries"]}
    assert entries == {"First shelf": 3, "Second shelf": 3} and names_unshown(packet, ("bracket",)), packet
    further = sorted(identity(name) for name in lists if name.startswith("further"))
    titles = {identity(name): spec["title"] for name, spec in lists.items()}
    assert packet["generation"].get("record_words_unshown_in") == {"bracket": [titles[each] for each in further[:2]]}, packet
    # Of the five further lists only the two that are named were looked up.
    assert {*asked} == {identity("first"), identity("second"), *further[:2]}


def test_a_value_that_the_index_does_not_cover_is_not_found(store, monkeypatch):  # noqa: F811
    """The design lists these under "Not found". When one of them is found, that text and the requirement must change."""
    lists = {"odd": {"title": "Odd things", "key": ["item"],
                     "fields": {"item": "string", "place": "link", "marks": "array, items: {type: string}",
                                "mood": "enum:wrenly,plain", "code": "string", "brand": "string", "size": "number"},
                     "rows": [{"item": "Tarvik", "place": "[[Quorvex]]", "marks": ["zindle"], "mood": "wrenly",
                               "code": "4711", "brand": "wi-fi", "size": 8265}]}}
    root = filled(store, monkeypatch, lists)
    assert recalled(root, "where is the tarvik?")[0]["records"]["entries"], "a name in a text field is found"
    for asked in ("quorvex", "zindle", "wrenly", "4711", "wi-fi", "8265"):
        packet, _cuts = recalled(root, f"where is the {asked}?")
        assert "records" not in packet and "record_words_unshown" not in packet["generation"], (asked, packet)
        assert packet["user_summary"].startswith(recall_summary._SUMMARY_NONE), (asked, packet)


@pytest.mark.parametrize("size", (None, 2500, 500))
def test_a_connector_recall_brings_the_stored_setting_of_the_thing_that_advice_is_asked_for(
    store, monkeypatch, size,  # noqa: F811
):
    """The setting stands only in a row about the thing, and advice on the thing depends on it."""
    gear = {"title": "Brew gear", "key": ["item"], "fields": {"item": "string", "setting": "string"},
            "rows": [{"item": "Halvard grinder", "setting": "dial 18 for washed beans"},
                     {"item": "Copper kettle", "setting": "93 degrees"}]}
    reading = {"title": "Reading", "key": ["book"], "fields": {"book": "string"}, "rows": [{"book": "The Glass Harbor"}]}
    root = filled(store, monkeypatch, {"gear": gear, "reading": reading})
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, root, command=command)

    with request_scope(owner_principal(surface="mcp")):
        reply = json.loads(default_serializer(bound(turn="What dial do you recommend on my Halvard grinder?", max_chars=size)))

    assert "error" not in reply
    if size != 500:
        assert "dial 18 for washed beans" in json.dumps(reply.get("records", {}))
        assert "The Glass Harbor" not in json.dumps(reply)
