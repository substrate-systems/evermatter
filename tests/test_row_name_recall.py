from dataclasses import replace

import pytest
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
    row_name_index,
    row_name_recall,
    row_names,
)
from evermatter.governance.principal import owner_principal, request_scope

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
    with request_scope(owner_principal(surface="mcp")), records_digest.open_reads(root) as reads:
        held = read_next_action.attach(packet, turn=turn)
        names = records_digest.lookup_names(root, packet, reads, turn, focus)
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


def test_a_weak_name_changes_the_step_only_where_it_is_likely(library, monkeypatch):
    """One everyday word in small letters leaves the reply as it is for a message without a name."""
    monkeypatch.setattr(record_word_recall, "_uncommon", lambda *_: frozenset())
    plain = recall(library, "is it there?")
    for turn in ("have we watched quillmere?", "Quillmere was busy.", "is the lamp there?", "Is it there? Sailing was fun"):
        packet = recall(library, turn)
        assert packet["next_action"] == plain["next_action"] and step(packet) == "slice_empty", turn
        assert packet["user_summary"] == plain["user_summary"], turn
    for turn, title in (("quillmere", "quillmere"), ("QUILLMERE?", "QUILLMERE"), ("what about QUILLMERE?", "QUILLMERE"),
                        ("back in two weeks", "two weeks")):
        packet = recall(library, turn)
        assert not entries(packet) and step(packet) == title, turn
        assert "nothing" not in packet["user_summary"].lower() and "title" in packet["user_summary"], turn
        assert "search_memory" in packet["next_action"]["say"], turn
        assert packet["budget"]["used_chars"] == len(packet["next_action"]["say"]) <= read_next_action.MAX_CHARS, turn


@pytest.mark.parametrize("state,more", [
    ("skill_check", {"skills": {"state": "ready", "items": [{"name": "Shelf"}]}}),
    ("method_reset", {"task_context": {"methods": {"reset": True}}}),
    ("method_selected", {"task_context": {"methods": {"items": [{"selection": "method_fit"}]}}}),
    ("review_due", {"stance": {"items": [{"review_due": True}]}}),
])
def test_a_weak_name_replaces_no_other_step(library, state, more):
    packet = recall(library, "quillmere?", **more)
    assert packet["generation"]["weak_row_name"] == "quillmere" and step(packet) == state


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
