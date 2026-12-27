"""Through the connector's own tool: what fitted_recall leaves for each of two equal recalls, read a second apart."""
import copy
import json
from datetime import UTC, datetime

from test_read_door_recall import *  # noqa: F403
from test_read_door_recall import ask, connector, recall  # noqa: F401
from test_recall_reply_fits import _packet as large_packet
from test_review_probe_a import entry, wire

from evermatter import read_door
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled


def test_q1_connector(ask, connector):  # noqa: F811
    began = datetime(2030, 1, 2, 3, 4, tzinfo=UTC).timestamp()
    windows = (began + 5, began + 5.9), (began + 6, began + 6.9)
    replies, marks = [], []
    for second in (5, 6):
        how, reply, _ = connector(large_packet(records=entry(second)), sampled=True)
        assert how == "served", how
        replies.append({name: value for name, value in reply.items() if name != "served_context_id"} if not hasattr(read_door, "note_fit") else reply)
        marks.append(list(getattr(ask.attempts[-1], "fit_marks", [])))
    print("Q1 cut blocks:", replies[0].get("omitted"), "| records in both:", all("records" in one for one in replies))
    if marks[0]:
        print("Q1 the wire reply matches its witness:", [read_door.fit_result(one) in left for one, left in zip(replies, marks)],
              "| same basis:", marks[0][0] == marks[1][0])
    found = judge(wire(replies[0]), wire(replies[1]), (marks[0], marks[1]), recall=True, observed=windows)
    print("Q1 first pair:", found.verdict, found.classes)
    print("Q1 forbids:", forbidding(found.verdict, found.classes), "asks again:", asks_again(found))
    again = settled(found, moved=False, marked=True, again=True)
    print("Q1 second pair:", again.verdict, forbidding(again.verdict, again.classes))
    same = connector(large_packet(records=entry(5)), sampled=True)[1]
    control = judge(wire(replies[0]), wire(same), (marks[0], list(getattr(ask.attempts[-1], "fit_marks", []))), recall=True, observed=(windows[0], windows[0]))
    print("Q1 control, the same second:", control.verdict, control.classes)
    assert not forbidding(found.verdict, found.classes)
