"""What recall says about rows that the words of a turn found: the entry, its call, the summary, the limits, the next step.

Which rows are found is the matter of `test_record_word_rules` and `test_record_words`. The world is theirs.
"""

from __future__ import annotations

import ast
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_collection_store_writer import store as store  # noqa: F401
from test_record_words import COLLECTIONS, identity, path
from test_record_words import world as world  # noqa: F401
from test_records_digest import lead, packet_of

from evermatter import (
    commands,
    memory_refs,
    read_next_action,
    recall_fit,
    recall_summary,
    record_word_index,
    record_word_recall,
    records_digest,
    records_rows,
)
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine.errors import QueryError

CABLE = "do i already own a zorblex cable?"
INDEXED = record_word_index.offered
CHECKS: list[tuple] = []
#: The writer handle of the world's store, which the tool's own query is served from.
SERVED: dict = {}


def check(*cases):
    """One statement about the reply. All run on one world, because building it is the slow part."""
    def keep(function):
        CHECKS.extend((function, (case,)) for case in cases) if cases else CHECKS.append((function, ()))
        return function
    return keep


def reached(name: str, match: str = "resolved", evidence: tuple[str, ...] = ("exact_alias",)) -> dict:
    title = COLLECTIONS[name]["title"]
    return lead(match=match, evidence=evidence, manifest=path(title), title=title, ref=memory_refs.memory_ref(identity(name)))


def recalled(root, turn: str, *items, focus: str = "", **packet) -> tuple[dict, list]:
    """The packet as recall leaves it for these leads, and the cuts that the next step may use."""
    out = packet_of(*items, **packet)
    with request_scope(owner_principal()):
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


def names_common(packet: dict, words: tuple[str, ...]) -> bool:
    """Whether `limits` names the words that too many rows hold, with the query that finds these rows."""
    said = " and ".join(f'"{word}"' for word in words)
    return packet["generation"].get("record_words_common") == list(words) and sum(
        said in limit and "query_records with th" in limit for limit in packet.get("limits", ())) == 1


@check(*COMMON.items())
def a_word_that_too_many_rows_hold_is_named_and_never_denied(world, _patch, asked):
    words, turn = asked
    packet, cuts = recalled(world, turn)
    assert "records" not in packet and not cuts and names_common(packet, words), packet
    assert packet["user_summary"].startswith("Records hold") and "Nothing in the part of memory" not in packet["user_summary"]
    assert all(f'"{word}"' in packet["user_summary"] for word in words)
    # A list that another route reached is no answer to the word either, whether its rows are shown or not.
    for route in ((), ("partial", ("lexical_partial",))):
        beside, _cuts = recalled(world, "tool loans: " + turn, reached("loans", *route))
        assert entry_of(beside, "loans") and names_common(beside, words) and "Nothing in" not in beside["user_summary"], route


@check()
def a_word_that_too_many_rows_hold_is_named_beside_what_was_found(world, _patch):
    packet, _cuts = recalled(world, CABLE + " or a bracket")
    assert names_common(packet, ("bracket",)) and packet["user_summary"].startswith("Memory found rows in Workshop gear")
    # A served row that holds the word is an answer to it.
    paired = recalled(world, "where is the quandrel? acme quandrel")[0]
    assert "record_words_common" not in paired["generation"], paired["generation"]


@check()
def a_word_that_too_many_rows_hold_is_named_however_the_recall_ended(world, monkeypatch):
    words, turn = ("bracket",), "do i have a bracket?"
    out_of_time, _cuts = recalled(world, turn, request_budget={"skipped": ["working_set.positions"], "truncated": []})
    assert names_common(out_of_time, words) and "found no lead" not in out_of_time.get("next_action", {}).get("say", "")
    assert "Nothing in" not in out_of_time["user_summary"]
    assert "Nothing in" not in recalled(world, turn, missing=[{"role": "records", "reason": "budget"}])[0]["user_summary"]
    for changes in ({"behind": ("x",)}, {"cut": True}, {"uncovered": {"x": record_word_index.TOO_MANY_ROWS}}):
        with monkeypatch.context() as patch:
            patch.setattr(record_word_index, "offered", state_of(**changes))
            patch.setattr(record_word_index, "request_pass", lambda _root: None)
            packet, _cuts = recalled(world, turn)
        assert names_common(packet, words) and recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"], changes
        assert packet["user_summary"].startswith("Records hold"), changes
    settings = records_digest.settings_for
    monkeypatch.setattr(records_digest, "settings_for", lambda root: replace(settings(root), max_chars=100))
    assert names_common(recalled(world, "tool loans: " + turn, reached("loans"))[0], words)
    # A reply that is cut to its room keeps this limit.
    assert not recall_summary._LIMIT_WORDS_COMMON.startswith(recall_fit._INCOMPLETE_ROWS)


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
    assert recall_summary._LIMIT_WORDS_UNCHECKED in packet["limits"]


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
    assert packet["user_summary"].startswith("Memory found rows in Workshop gear"), packet
    say = packet.get("next_action", {}).get("say", "")
    assert "found no lead" not in say


def test_an_unfinished_move_does_not_deny_the_rows():
    packet = {"budget": {"limit_chars": 6000, "used_chars": 0}}
    with request_scope(owner_principal()):
        read_next_action.attach_unfinished(packet, found_rows=True)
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
    assert records_digest._how_to_read(SimpleNamespace(reach=SimpleNamespace(route=route)), matched) == said


def test_a_text_field_that_refers_to_another_row_is_not_indexed():
    """A reply never shows such a field, so a match in it could not be explained."""
    def spec(kind, references=None):
        return SimpleNamespace(type=kind, references=references)

    fields = {"item": spec("string"), "maker": spec("string", object()), "price": spec("number")}
    manifest = SimpleNamespace(schema=SimpleNamespace(natural_key=("item",), fields=fields),
                               item_presentation=None, title_lookup=None)
    assert record_word_index.indexable_fields(manifest) == [("item", True)]
