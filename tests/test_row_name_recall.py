import json
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_surface import read_by_an_agent  # noqa: F401 - binds the surface for each test here
from test_collection_store_writer import store as store  # noqa: F401
from test_record_words import filled
from test_records_digest import packet_of

from evermatter import (
    commands,
    read_next_action,
    recall_fit,
    recall_summary,
    record_word_recall,
    records_digest,
    request_budget,
    row_name_index,
    row_name_recall,
    row_names,
)
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine.errors import QueryError

SECONDS = row_name_recall.SECONDS
BOOKS = {"title": "Shelf", "key": ["code"], "fields": {"code": "integer", "label": "string", "city": "string"},
         "rows": [{"code": i, "label": label, "city": "Silver Lake City"} for i, label in enumerate((
             "The Lantern's Hour", "Quillmere", "Sailing", "Dr. Quill's Clinic", "青空文庫", "1984",
             "Lamp", "Winter Lamp Stand", "Two Weeks", "Red blue green four five six seven eight nine"))]}
LOG = {"title": "Visits", "key": ["place", "day"], "fields": {"place": "string", "day": "integer"},
       "rows": [{"place": "North Quay Inn", "day": n} for n in range(12)] + [{"place": "Silver Moon Inn", "day": 20}]}


@pytest.fixture
def library(store, monkeypatch):  # noqa: F811
    root = filled(store, monkeypatch, {"shelf": BOOKS, "visits": LOG})
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    return root


def recall(root, turn, *leads, focus="", **more):
    """The Records steps of `commands.op_activate_context`, in their order."""
    packet = packet_of(*leads, **more)
    if not leads:
        packet["turn_slice"]["state"] = "empty"
    with request_scope(owner_principal(surface="mcp")), ExitStack() as stack:
        names = records_digest.lookup_names(root, packet, turn, focus)
        reads = stack.enter_context(records_digest.open_reads(root))
        held = read_next_action.attach(packet, turn=turn)
        if names is not None and names.groups:
            held = read_next_action.hold(packet, held)
        cuts = records_digest.for_packet(root, packet, reads, turn=turn, focus=focus, names=names)
        read_next_action.settle_records(packet, cuts, held, turn=turn)
        recall_summary.attach(packet)
    return packet


def step(packet):
    action = packet.get("next_action") or {}
    return (action.get("args") or {}).get("title") or action.get("state")


def entries(packet):
    return packet.get("records", {}).get("entries", [])


def labels(packet):
    return [row["values"]["label"] for entry in entries(packet) for row in entry.get("rows", ())]


def test_whole_names_in_turn_and_focus(library, monkeypatch):
    monkeypatch.setattr(record_word_recall, "_uncommon", lambda _root, stems, _seconds: frozenset(stems))
    for turn, label in [("what did I think of the lanterns hour?", "The Lantern's Hour"),
                        ("when was I last at dr quills clinic", "Dr. Quill's Clinic"),
                        ("have we watched Quillmere?", "Quillmere"), ("Quillmere?", "Quillmere"),
                        ("what about Quillmere’s?", "Quillmere"), ("青空文庫です", "青空文庫"),
                        ("is the Winter Lamp Stand here?", "Winter Lamp Stand")]:
        assert labels(recall(library, turn)) == [label], turn
    assert labels(recall(library, "Is it good?", focus="Quillmere")) == ["Quillmere"]
    assert labels(recall(library, "find Quillmere and dr quills clinic")) == ["Dr. Quill's Clinic", "Quillmere"]
    monkeypatch.setattr(record_word_recall, "_uncommon", lambda *_: frozenset())
    for turn in ("Sailing boats", "Is it sunny? Sailing boats", "back in two weeks", "Silver Lake City",
                 "1984?", "the hour was late and the lantern's glass broke", "Red blue green four five six seven eight nine"):
        assert not entries(recall(library, turn)), turn


@pytest.mark.parametrize("turn,piece,spelling,expected", json.loads(
    (Path(__file__).parent / "fixtures/row_name_spellings.json").read_text(encoding="utf-8")))
def test_a_stored_spelling_stands_in_the_turn_with_its_signs(turn, piece, spelling, expected):
    at = turn.index(piece)
    assert row_names.stands(turn, at, at + len(piece), spelling) is expected


def labelled(store, monkeypatch, *labels, **other):  # noqa: F811
    """A vault with one list, whose rows have these labels, and an alias each where `other` gives them."""
    rows = [{"code": n, "label": label, "alias": alias}
            for n, (label, alias) in enumerate(zip(labels, other.get("aliases") or labels, strict=True))]
    root = filled(store, monkeypatch, {"shelf": {"title": "Shelf", "key": ["code"], "rows": rows, "fields": {
        "code": "integer", "label": "string", "alias": "string"}}})
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    settings = records_digest.settings_for(root)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, rows=10, max_chars=12000))
    return root


def test_names_that_share_a_key_are_told_apart_by_what_the_turn_writes(store, monkeypatch):  # noqa: F811
    root = labelled(store, monkeypatch, "V", "V++", "Résumé", "Resume",
                    "Tin V Lantern", "The Tin V++ Lantern", "Tin V++ Lantern")
    for turn, expected in (
        ("please explain V++", {"V++": 1}), ("please explain V", {"V": 1}),
        ("compare Résumé and Resume", {"Résumé": 1, "Resume": 1}),
        # A strong name comes in the spelling of the turn first. Case and the article make no other name, but signs do.
        ("where is my tin v lantern?", {"tin v lantern": 1, "Tin V++ Lantern": 2}),
        ("where is my tin v++ lantern?", {"tin v++ lantern": 2, "Tin V Lantern": 1}),
        ("where is the tin v++ lantern?", {"the tin v++ lantern": 1, "tin v++ lantern": 1, "Tin V Lantern": 1}),
        # No stored name is written so, and three real words find a name in any spelling.
        ("where is my tin-v-lantern?", {"tin-v-lantern": 3}),
    ):
        entry, = entries(recall(root, turn))
        found = entry["matched"].get("counts") or {entry["matched"]["words"][0]: entry["matched"]["rows"]}
        assert list(found.items()) == list(expected.items()), turn
        assert entry["matched"]["rows"] == len(entry["rows"]) == sum(expected.values()), turn


def test_the_written_spelling_of_a_strong_name_comes_first_and_hides_no_other(store, monkeypatch):  # noqa: F811
    plain, signed, asked = "Night Tram North Line", "Night Tram: North Line", "Who Moved Seven Lamps"
    root = labelled(store, monkeypatch, *[plain] * 4, signed, *[f"Else {n}" for n in range(4)], asked, f"{asked}?",
                    aliases=[*[f"Other {n}" for n in range(5)], *[plain] * 4, "Other 5", "Other 6"])
    entry, = entries(recall(root, f"when does {signed} run?"))
    assert list(entry["matched"]["counts"].items()) == [(signed, 1), (plain, 8)] and entry["matched"]["rows"] == 9
    assert [row["values"]["label"] for row in entry["rows"]] == [signed, *[plain] * 4], "five rows for one name"
    assert entry["summary"].count("title=") == 1, "one call lists both spellings"
    # The sign can belong to the sentence.
    assert labels(recall(root, f"have we seen {asked}?")) == [f"{asked}?", asked]


def test_another_spelling_in_another_collection_is_served_after_the_written_one(store, monkeypatch):  # noqa: F811
    spellings = {"east": "Night Tram: North Line", "west": "Night Tram North Line"}
    root = filled(store, monkeypatch, {name: {**BOOKS, "title": name.title(), "rows": [{"code": 1, "label": label}]}
                                       for name, label in spellings.items()})
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    settings = records_digest.settings_for(root)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, rows=10, max_chars=12000))
    for name, label in spellings.items():
        found = entries(recall(root, f"when does {label} run?"))
        assert found[0]["collection"]["title"] == name.title() and len(found) == 2, label
        assert {row["values"]["label"] for entry in found for row in entry["rows"]} == set(spellings.values()), label


def test_rows_of_one_name_in_two_fields_are_joined_before_the_bound_and_the_count(store, monkeypatch):  # noqa: F811
    here, other = ["North Quay Inn"] * 4, [f"Else {n}" for n in range(4)]
    root = labelled(store, monkeypatch, *here, *other, *here[:1], aliases=[*other, *here, *here[:1]])
    entry, = entries(recall(root, "what about North Quay Inn?"))
    assert entry["matched"]["rows"] == 9, "each row counts once, whichever field names it"
    assert len(entry["rows"]) == row_names.MAX_ROWS


def test_a_name_that_was_finished_survives_the_end_of_the_time(library, monkeypatch):
    """The time ends while the second name is looked up in the index."""
    clock, snapshot = [0.0], row_name_index.snapshot

    @contextmanager
    def watched(*args):
        with snapshot(*args) as index:
            index.db.set_trace_callback(
                lambda sql: "FROM names" in sql and "'quillmere'" in sql and clock.__setitem__(0, 1e6))
            yield index

    monkeypatch.setattr(row_name_index, "snapshot", watched)
    monkeypatch.setattr(row_name_recall, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    with request_scope(owner_principal(surface="mcp")), records_digest.open_reads(library) as reads:
        names = row_name_recall.find(library, ("", "compare the Winter Lamp Stand and Quillmere"), reads, 60)
    assert clock[0], "the time never ended"
    assert [group.text for held in names.groups.values() for group in held] == ["Winter Lamp Stand"]
    assert sum(map(len, names.found.matches.values())) == 1 and names.found.state == record_word_recall.INCOMPLETE


def test_a_count_of_the_pages_that_fails_or_takes_the_time_loses_no_written_name(library, monkeypatch):
    """The count of a two-word name's words can fail, or run past its bound. The turn writes the name as the row does."""
    turn = "which shelf holds The Lantern's Hour now?"
    clock = [0.0]

    def fails(*_):
        raise RuntimeError("no count")

    for count in (fails, lambda *_: clock.__setitem__(0, 1e6), lambda *_: clock.__setitem__(0, 1e6) or frozenset({"lantern"})):
        clock[0] = 0.0
        with monkeypatch.context() as patched:
            patched.setattr(record_word_recall, "_uncommon", count)
            patched.setattr(row_name_recall, "time", SimpleNamespace(monotonic=lambda: clock[0]))
            packet = recall(library, turn)
        assert labels(packet) == ["The Lantern's Hour"]
        assert recall_summary._LIMIT_NAMES_UNCHECKED in " ".join(packet["limits"])


def test_the_lookup_of_names_has_a_time_of_its_own(library, monkeypatch):
    """A block whose own time is as good as gone still gets the names, and says that it could not read the rows."""
    settings = records_digest.settings_for(library)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, deadline_s=1e-9))
    with request_scope(owner_principal(surface="mcp")):
        names = records_digest.lookup_names(library, packet_of(), "have we watched Quillmere?", "")
    assert [group.text for held in names.groups.values() for group in held] == ["Quillmere"]


@pytest.mark.parametrize("slow", ["_uncommon", "_leaves_rows_out"])
def test_a_time_that_ends_before_the_reader_closes_loses_no_finished_name(library, monkeypatch, slow):
    """Defect: the reader ends with an error once its time is over, and that error dropped the names."""
    monkeypatch.setattr(row_name_recall, "SECONDS", 1.0)
    late = lambda *_: time.sleep(1.1)  # noqa: E731
    monkeypatch.setattr(record_word_recall if slow == "_uncommon" else row_name_recall, slow, late)
    if slow != "_uncommon":
        monkeypatch.setattr(record_word_recall, "_uncommon", lambda *_: frozenset())
    with request_scope(owner_principal(surface="mcp")):
        names = records_digest.lookup_names(library, packet_of(), "which shelf holds The Lantern's Hour now?", "")
    assert [group.text for held in names.groups.values() for group in held] == ["The Lantern's Hour"]


@pytest.mark.parametrize("unread", ["skipped", "refused"])
def test_a_recall_without_time_for_the_rows_gives_the_call_that_finds_them(library, monkeypatch, unread):
    """Defect: with no time left for the rows, the reply said nothing of the collection, or gave a call that lists it."""
    turn = "which shelf holds The Lantern's Hour now?"
    with request_scope(owner_principal(surface="mcp")):
        names = records_digest.lookup_names(library, packet_of(), turn, "")
        if unread == "skipped":
            monkeypatch.setattr(records_digest, "_window", lambda *_: 0.0)
        else:
            monkeypatch.setattr(records_digest, "_read_held", lambda *_, **__: (_ for _ in ()).throw(QueryError("QUERY_TIMEOUT")))
        packet = packet_of()
        cuts = records_digest.for_packet(library, packet, None, turn=turn, names=names)
    [entry] = entries(packet)
    assert entry["state"] == ("header" if unread == "skipped" else "unavailable") and "rows" not in entry
    assert entry["collection"]["title"] == "Shelf" and "The Lantern's Hour" in entry["summary"]
    assert [(cut.arguments["action"], cut.arguments["title"]) for cut in cuts] == [("find_title", "The Lantern's Hour")]
    # A block without room for the entry says so in its state, and the row was found all the same.
    for state in (entry["state"], "no_room", "omitted"):
        entry["state"] = state
        recall_summary.attach(packet)
        assert packet["user_summary"].startswith("Memory found rows in Shelf"), (state, packet["user_summary"])


@pytest.mark.parametrize("left, lookup", [(9.0, 1.0), (1.9, 0.5), (1.2, 0.06)])
def test_the_lookup_of_names_leaves_the_rows_their_time(library, monkeypatch, left, lookup):
    """The recall has `left` seconds, of which one is its reserve. The rows keep 0.4 s, or most of what there is."""
    monkeypatch.setattr(row_name_recall, "SECONDS", 1.0)
    settings, asked = records_digest.settings_for(library), []
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, deadline_s=0.4))
    monkeypatch.setattr(row_name_recall, "find", lambda _root, _texts, _reads, seconds: asked.append(seconds))
    monkeypatch.setattr(request_budget, "current", lambda: SimpleNamespace(remaining=lambda: left))
    with request_scope(owner_principal(surface="mcp")):
        records_digest.lookup_names(library, packet_of(), "which shelf holds Quillmere?", "")
    assert asked == [pytest.approx(lookup, abs=0.05)]


def test_a_slow_read_of_the_vocabulary_loses_no_written_name(library, monkeypatch):
    """The time bounds here are those of a service, not the long ones of `filled`."""
    monkeypatch.setattr(row_name_recall, "SECONDS", SECONDS)
    stops = row_names.stopwords
    monkeypatch.setattr(row_names, "stopwords", lambda root: time.sleep(0.1) or stops(root))
    with request_scope(owner_principal(surface="mcp")):
        names = records_digest.lookup_names(library, packet_of(), "which shelf holds The Lantern's Hour now?", "")
    assert [group.text for held in names.groups.values() for group in held] == ["The Lantern's Hour"]


def test_a_long_message_keys_few_stretches_by_themselves(library, monkeypatch):
    keyed, keys = [], row_names.keys
    monkeypatch.setattr(row_names, "keys", lambda text, stops: keyed.append(text) or keys(text, stops))
    for words, name in ((" ".join(f"word{n}" for n in range(500)), "Quillmere"),
                        ("".join(chr(0x4E00 + n) for n in range(1500)), "青空文庫")):
        before = len(keyed)
        with records_digest.open_reads(library) as reads:
            names = row_name_recall.find(library, ("", f"about {name} {words}"), reads, 60)
        assert len(names.found.matches) == 1 and names.found.state == "complete"
        assert not [text for text in keyed[before:] if len(text) > len(name)]


def test_a_walk_cut_by_the_time_serves_what_it_found(library, monkeypatch):
    asks = row_name_recall._asks

    def slow(db, until):
        ask, asked = asks(db, until), []
        return lambda keys, nearest: not asked.append(keys) and len(asked) == 1 and ask(keys, nearest)

    monkeypatch.setattr(row_name_recall, "_asks", slow)
    packet = recall(library, "find Quillmere and dr quills clinic")
    assert labels(packet) == ["Quillmere"]
    assert recall_summary._LIMIT_NAMES_UNCHECKED in " ".join(packet["limits"])


@pytest.mark.parametrize("state,more", [
    ("slice_empty", {}),
    ("skill_check", {"skills": {"state": "ready", "items": [{"name": "Shelf"}]}}),
    ("method_reset", {"task_context": {"methods": {"reset": True}}}),
    ("method_selected", {"task_context": {"methods": {"items": [{"selection": "method_fit"}]}}}),
    ("review_due", {"stance": {"items": [{"review_due": True}]}}),
])
def test_a_weak_name_changes_only_the_first_sentence_and_only_where_it_is_likely(library, monkeypatch, state, more):
    """One everyday word in small letters leaves the reply as it is for a message without a name."""
    monkeypatch.setattr(record_word_recall, "_uncommon", lambda *_: frozenset())
    plain = recall(library, "is it there?", **more)
    assert step(plain) == state
    for turn, likely in (("have we watched quillmere?", False), ("Quillmere was busy.", False),
                         ("is the lamp there?", False), ("Is it there? Sailing was fun", False), ("quillmere", True),
                         ("QUILLMERE?", True), ("what about QUILLMERE?", True), ("back in two weeks", True)):
        packet = recall(library, turn, **more)
        assert not entries(packet) and packet["next_action"] == plain["next_action"], turn
        if likely:
            assert packet["user_summary"].startswith(recall_summary._SUMMARY_WEAK_NAME), turn
            assert "nothing" not in packet["user_summary"].lower(), turn
        else:
            assert packet["user_summary"] == plain["user_summary"], turn


@pytest.mark.parametrize("turn", ["quillmere?", "what is there?"])
def test_a_recall_that_ran_out_of_time_says_that_first(library, turn):
    """A sentence about names in Records would hide that the pages were not searched either."""
    row_name_index.reset(library)  # so the names were not checked in full
    late = {"missing": [{"role": "relevant", "reason": "task_lookup_budget"}]}
    packet = recall(library, turn, **late)
    assert packet["user_summary"].startswith(recall_summary._SUMMARY_UNFINISHED)
    assert step(packet) == "unfinished"
    assert recall_summary._LIMIT_NAMES_UNCHECKED in packet["limits"]
    assert row_name_index.run_pass(library)
    packet = recall(library, turn, **late)
    assert packet["user_summary"].startswith(recall_summary._SUMMARY_UNFINISHED) and step(packet) == "unfinished"


def test_a_row_found_by_name_does_not_hide_that_the_time_ran_out(library):
    packet = recall(library, "have we watched Quillmere?", missing=[{"role": "relevant", "reason": "task_lookup_budget"}])
    assert labels(packet) == ["Quillmere"]
    assert packet["user_summary"].startswith(recall_summary._LIMIT_OUT_OF_TIME) and "Shelf" in packet["user_summary"]


def test_a_whole_recall_holds_room_for_the_step_only_where_a_name_was_found(library, monkeypatch):
    """The held room is taken from the notices and the rows of the same reply."""
    charged, attach, hold = [], read_next_action.attach, read_next_action.hold
    monkeypatch.setattr(read_next_action, "attach", lambda packet, **more: charged.append(attach(packet, **more)) or charged[-1])
    monkeypatch.setattr(read_next_action, "hold", lambda packet, held: charged.append(hold(packet, held)) or charged[-1])
    with request_scope(owner_principal(surface="mcp")):
        packet = commands.op_activate_context(library, turn="quillmere?")
        assert charged == [len(packet["next_action"]["say"])]
        assert step(packet) == "skill_check" and packet["user_summary"].startswith("A title may match in Records.")
        charged.clear()
        packet = commands.op_activate_context(library, turn="what about North Quay Inn?")
        assert charged[1:] == [read_next_action.MAX_CHARS] and step(packet) == "North Quay Inn"


def test_the_step_keeps_its_own_charge_without_room_for_more():
    packet = {"budget": {"limit_chars": 300, "used_chars": 100}}
    assert read_next_action.hold(packet, 40) == 300 - 60 == packet["budget"]["used_chars"] - 60
    packet = {"budget": {"limit_chars": 299, "used_chars": 100}}
    assert read_next_action.hold(packet, 40) == 40 and packet["budget"]["used_chars"] == 100


def test_shared_part_lists_the_rows_but_does_not_show_them(library):
    packet = recall(library, "what about North Quay Inn?")
    entry, = entries(packet)
    assert entry["matched"]["rows"] == 12 and not entry.get("rows")
    assert packet["next_action"]["args"]["title"] == "North Quay Inn"


def test_reply_keeps_the_call_before_a_word_lead(library, monkeypatch):
    settings = records_digest.settings_for(library)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, max_chars=8000))
    packet = recall(library, "when was I last at dr quills clinic?")
    entries(packet)[0]["rows"][0]["values"]["review"] = "Long review. " * 120
    packet["task_context"] = {"candidates": [{"title": "Clinic", "ref": "x" * 2500}]}
    with request_scope(owner_principal(surface="mcp")):
        for limit in range(600, 1700, 40):
            fit = recall_fit.fit(packet, {}, limit)
            if fit and entries(fit.reply) and not entries(fit.reply)[0].get("rows"):
                assert entries(fit.reply)[0]["collection"]["title"] == "Shelf"
                assert fit.reply["next_action"]["args"]["title"] == "dr quills clinic"
                break
        else:
            pytest.fail("the reply lost the row without keeping its title and call")


def test_the_row_that_the_message_names_stays_before_other_rows_and_later_leads(library, monkeypatch):
    """The call that finds the row is worth less than the row: few agents make a second call."""
    settings = records_digest.settings_for(library)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, max_chars=8000))
    packet = recall(library, "when was I last at dr quills clinic?")
    packet["records"]["entries"].append({
        "collection": {"title": "Tools", "ref": "evermatter://memory/tools"}, "state": "ready",
        "rows": [{"values": {"label": "A long description. " * 60}}]})
    packet["task_context"] = {"candidates": [{"title": f"Lead {n}", "ref": "x" * 400} for n in range(5)]}
    leads, dropped = {}, 0
    with request_scope(owner_principal(surface="mcp")):
        for limit in range(600, 6000, 100):
            fit = recall_fit.fit(packet, {}, limit)
            if fit is None:
                continue
            found = entries(fit.reply)
            leads[limit] = len((fit.reply.get("task_context") or {}).get("candidates", ()))
            if labels(fit.reply) == ["Dr. Quill's Clinic"]:
                assert fit.reply["next_action"].get("state") != "records_query", fit.reply["next_action"]
                dropped += 1
                assert fit.reply["records"]["omitted"] == 1 and fit.reply["records"]["state"] == "partial"
            elif len(found) < 2:
                assert leads[limit] <= 1, (limit, "a later lead took the room of the row")
    assert dropped > 5, leads


def test_a_long_turn_and_an_unread_commit_report_the_gap(library, monkeypatch):
    assert "names" in " ".join(recall(library, "word " * 513)["limits"]).lower()
    row_name_index.reset(library)
    requested = []
    monkeypatch.setattr(row_name_index, "request_pass", requested.append)
    packet = recall(library, "dr quills clinic")
    assert requested and not entries(packet)
    assert "names" in " ".join(packet["limits"]).lower()
    assert "nothing" not in packet["user_summary"].lower()


def test_a_collection_reached_by_path_keeps_the_named_row_first(library):
    from test_record_words import path
    from test_records_digest import lead

    shelf = lead(title="Shelf", manifest=path("Shelf"), ref=None)
    entry, = entries(recall(library, "Shelf and Quillmere", shelf))
    assert entry["rows"][0]["values"]["label"] == "Quillmere"
    assert entry["reached_by"] == "exact_alias"


def test_an_index_hit_is_checked_against_the_current_value(library):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(row_name_index.sidecar_path(library))) as index:
        with index:
            index.execute("UPDATE names SET row_id=(SELECT row_id FROM names WHERE spelling='Sailing') "
                          "WHERE spelling='Quillmere'")
    assert not entries(recall(library, "have we watched Quillmere?"))


def test_name_matches_take_the_remaining_places_after_a_named_collection(store, monkeypatch):  # noqa: F811
    from test_record_words import path
    from test_records_digest import lead

    lists = {name: {**BOOKS, "title": name.title(), "rows": [{"code": 1, "label": "North Quay Inn"}]}
             for name in ("east", "south", "west", "north")}
    root = filled(store, monkeypatch, {"shelf": BOOKS, **lists})
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    settings = records_digest.settings_for(root)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, max_chars=12000))
    shelf = lead(title="Shelf", manifest=path("Shelf"), ref=None)
    result = entries(recall(root, "Shelf and North Quay Inn", shelf))
    assert result[0]["collection"]["title"] == "Shelf"
    assert [bool(item.get("rows")) for item in result] == [True, True, True, False, False]
    assert all(item["matched"]["rows"] == 1 for item in result[1:])


def test_an_existing_review_takes_priority_over_a_title(library):
    packet = packet_of()
    packet["stance"] = {"items": [{"review_due": True}]}
    with request_scope(owner_principal(surface="mcp")):
        held = read_next_action.attach(packet, hold=True)
        cuts = records_digest.for_packet(library, packet, turn="what about North Quay Inn?")
        read_next_action.settle_records(packet, cuts, held)
        assert packet["next_action"]["state"] == "review_due"


def test_a_second_name_in_the_same_collection_gets_its_own_count_and_call(library):
    packet = recall(library, "compare Silver Moon Inn and North Quay Inn")
    entry, = entries(packet)
    assert len(entry["rows"]) == 1 and "Silver Moon Inn" in entry["rows"][0]["key"]
    assert packet["next_action"]["args"]["title"] == "North Quay Inn"
    assert entry["matched"]["counts"] == {"Silver Moon Inn": 1, "North Quay Inn": 12}


def test_repeating_a_shared_title_without_its_article_never_counts_a_row_twice(store, monkeypatch):  # noqa: F811
    visits = {**LOG, "rows": [{"place": "The North Quay Inn", "day": n} for n in range(12)]}
    root = filled(store, monkeypatch, {"visits": visits})
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    entry, = entries(recall(root, "The North Quay Inn, or North Quay Inn?"))
    assert entry["matched"]["rows"] == 12 and not entry.get("rows")


def test_a_leading_stopword_does_not_give_other_spellings_the_five_rows(store, monkeypatch):  # noqa: F811
    from test_records_title_lookup import TWIN, add, create

    plain, signed = "The Night Tram North Line", "Night Tram: North Line"
    root = filled(store, monkeypatch, {})
    create(store, TWIN, "Timetables")
    for edition, title in enumerate([plain] * 6 + [signed]):
        add(store, TWIN, str(edition), title)
    monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS")
    assert row_name_index.run_pass(root)
    settings = records_digest.settings_for(root)
    monkeypatch.setattr(records_digest, "settings_for", lambda _: replace(settings, rows=10, max_chars=12000))
    entry, = entries(recall(root, f"when does the {signed} run?"))
    assert [row["values"]["work_name"] for row in entry["rows"]] == [signed, *[plain] * 4]
    assert list(entry["matched"]["counts"].values()) == [1, 6]
    assert entry["matched"]["rows"] == 7
