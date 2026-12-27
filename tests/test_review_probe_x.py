"""Round 2 probe: the witness of the fit against what the service sends (X)."""
import pytest
from test_read_door_recall import *  # noqa: F403
from test_read_door_recall import ask, connector, recall  # noqa: F401
from test_read_door_shadow import mcp, saves
from test_recall_reply_fits import _packet as large_packet
from test_vocabulary_registries import _served

from evermatter import read_door, reporting_detail, write_intake_notice
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled


@pytest.mark.skipif(not hasattr(read_door, "note_fit"), reason="base")
def test_x1_the_witness_and_the_reply_of_a_real_service(tmp_path, monkeypatch):
    vault, call = _served(tmp_path, monkeypatch)
    marks = []
    token = read_door._LEFT.set(marks)
    try:
        reply = call("recall_context", {"turn": "What does the ledger say?", "max_chars": 2000})
    finally:
        read_door._LEFT.reset(token)
    bare = {name: value for name, value in reply.items() if name != "reporting_detail"}
    print("X1 witness matches as sent:", read_door.fit_result(reply) in marks, "| less reporting_detail:", read_door.fit_result(bare) in marks)
    assert read_door.fit_result(reply) in marks


@pytest.mark.parametrize("line", [False, True], ids=["before the transport", "as it is sent"])
def test_x2_two_right_recalls_whose_save_notices_left_another_room(ask, connector, monkeypatch, line):  # noqa: F811

    said, seen = {}, {}
    for side in ("worker", "engine"):
        text = "One save of yours failed: Harbour tide tables for the north quay. Send it again, or drop it. " * 3 if side == "worker" else None
        with monkeypatch.context() as patch:
            patch.setattr(write_intake_notice, "caller_counts", lambda *_a, **_k: object() if text else None)
            from evermatter import write_intake_recall
            patch.setattr(write_intake_recall.RecallNotices, "_notice", lambda self, level, *, released=True: text)
            patch.setattr(write_intake_recall.RecallNotices, "_named", lambda self, level: frozenset())
            marks = []
            token = read_door._LEFT.set(marks)
            try:
                how, reply, _ = connector(large_packet(), sampled=True, arguments={"max_chars": 3000})
            finally:
                read_door._LEFT.reset(token)
            print("X2", side, "marks by kind", sorted({one.partition(":")[0] for one in marks}))
        assert how == "served", how
        said[side] = {**reply, "reporting_detail": reporting_detail.CHOICES["plain"]} if line else reply
        kept = [*marks, *(getattr(ask.attempts[-1], "fit_marks", None) or ())]
        seen[side] = kept if side == "worker" else [one for one in kept if not one.startswith(("cut_out", "python_"))]
    print("X2", "as sent" if line else "before", "omitted", said["worker"].get("omitted"), "|", said["engine"].get("omitted"),
          "| notice", "save_notice" in said["worker"], "save_notice" in said["engine"])
    found = judge(mcp(said["worker"]), mcp(said["engine"]), (seen["worker"], seen["engine"]), recall=True, lets_go=lambda _name: True)
    end = settled(found, moved=False, marked=True, again=False)
    print("X2 ->", found.verdict, found.classes[:6], found.notice, "| settled", end.verdict, "forbids", forbidding(end.verdict, end.classes)[:5], "asks again", asks_again(end))
    assert not forbidding(end.verdict, end.classes)


@pytest.mark.skipif(not hasattr(read_door, "note_fit"), reason="base")
@pytest.mark.parametrize("line", [False, True], ids=["before the transport", "as it is sent"])
def test_x3_a_summary_whose_words_about_saves_nobody_can_tell(line):
    from evermatter import read_door_shadow
    more = {"reporting_detail": reporting_detail.CHOICES["plain"]} if line else {}
    basis = read_door.FIT_BASIS + "a" * 8 + ":" + "b" * 8
    reply = {"user_summary": "Two boats fit."}
    known = [basis, read_door.fit_result(reply)]
    sent = {**reply, **more}
    print("X3", "as sent" if line else "before", "proved fit:", read_door_shadow._one_fit(sent, sent, known, known, cut=False, vocabulary=True))
