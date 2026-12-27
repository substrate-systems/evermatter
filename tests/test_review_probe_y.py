"""Round 3 probe: the witness of a cut recall and the block of open saves that the transport adds for a signed-in caller (Y)."""
import dataclasses
import json
from collections import Counter

import pytest
from test_read_door_shadow import mcp, saves
from test_recall_reply_fits import _packet as large_packet

from evermatter import command_surface, read_door, recall_summary, reporting_detail, write_intake, write_intake_recall
from evermatter.governance.authorization_transport import release_receipt
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.read_door_shadow import asks_again, compare as judge, forbidding, settled


def said_of(monkeypatch, *titles, **how):
    with monkeypatch.context() as patch:
        patch.setattr(write_intake_recall.RecallNotices, "send", lambda self, _reply, _form: self)
        return saves(*titles, **how)


def sent(vault, monkeypatch, notices, room, signed, engine=False, **wrong):
    """One recall as the service sends it: the real fit, the real release of the block of open saves, the real last line."""
    packet, marks = large_packet(**wrong), []
    delivery = write_intake.ReceiptDelivery()
    with monkeypatch.context() as patch:
        patch.setattr(write_intake_recall, "read", lambda _root, released, notice: (dataclasses.replace(notices, checked=signed), released))
        patch.setattr(write_intake.ReceiptDelivery, "check_release", lambda self, *_a, **_k: True)
        tokens = [(read_door._LEFT, read_door._LEFT.set(marks)), (write_intake._RECEIPT_DELIVERY, write_intake._RECEIPT_DELIVERY.set(delivery))]
        principal = local_owner_principal(surface="mcp")
        try:
            with request_scope(principal):
                reply = command_surface.fitted_recall(packet, recall_summary.project(packet, "compact"), [], {"max_chars": room}, vault)
                if signed:
                    assert delivery.recall_settled and delivery.recall_block, "control: the transport adds this block"
                    delivery.unsettled = delivery.unsettled or (vault, ())
                    reply = release_receipt(delivery, principal, reply, check_boundary=lambda: None, rewrite=lambda change: change(reply))
        finally:
            for var, token in tokens:
                var.reset(token)
    if engine:
        marks = [one for one in marks if one.startswith("recall_fit")]
    return reporting_detail.with_guidance(reply, reporting_detail.CHOICES["plain"]), marks


@pytest.mark.parametrize("signed", [False, True], ids=["no sign-in", "signed in"])
def test_y1(vault, monkeypatch, signed):
    named = said_of(monkeypatch, "Harbour tide tables for the north quay", "Fog log of the eastern pier")
    uncounted = said_of(monkeypatch, "Harbour tide tables for the north quay", "Fog log of the eastern pier", uncounted=True)
    seen, shown = Counter(), 0
    for room in range(2500, 7001, 250):
        try:
            worker, left = sent(vault, monkeypatch, named, room, signed)
            engine, kept = sent(vault, monkeypatch, uncounted, room, signed, engine=True)
        except Exception as error:  # noqa: BLE001
            seen["no reply: " + type(error).__name__ + str(error)[:80]] += 1
            continue
        found = settled(judge(mcp(worker), mcp(engine), (left, kept), recall=True, lets_go=lambda _name: True), moved=False, marked=True, again=False)
        bad = forbidding(found.verdict, found.classes)
        bare = {name: value for name, value in worker.items() if name != "reporting_detail"}
        seen["witness matches", read_door.fit_result(bare) in left] += 1
        seen[found.verdict, bool(bad), asks_again(found)] += 1
        if bad and shown < 2:
            shown += 1
            print("Y1 signed", signed, "room", room, found.verdict, bad[:6], "| block sent", "unsettled_writes" in worker, "unsettled_writes" in engine)
    print("Y1 signed", signed, dict(seen))


LINE = "Moor the second boat at the north quay before noon, and never beside the ferry, whose wash lifts it over the wall."


@pytest.mark.parametrize("signed", [False, True], ids=["no sign-in", "signed in"])
def test_y2(vault, monkeypatch, signed):
    """The same open saves in both replies. Only the worker has no titles yet, and the recall is cut to its size."""
    from evermatter import context_task

    def linked(why):
        block = json.loads(json.dumps(large_packet()["task_context"]))
        for at, item in enumerate(block["candidates"]):
            item["links"] = [{"target_ref": f"evermatter://memory/00000000-0000-4000-8000-0000000000e{at}", "title": f"Berth {at}", "why": why}]
        return {"task_context": context_task._with_generation(block)}

    named = said_of(monkeypatch, "Harbour tide tables for the north quay", "Fog log of the eastern pier")
    seen, shown = Counter(), 0
    for room in range(3000, 7001, 500):
        try:
            worker, left = sent(vault, monkeypatch, named, room, signed, **linked("linked (out)"))
            engine, kept = sent(vault, monkeypatch, named, room, signed, engine=True, **linked("linked (out): " + LINE))
        except Exception as error:  # noqa: BLE001
            seen["no reply: " + type(error).__name__ + str(error)[:80]] += 1
            continue
        left = [*left, read_door.mark({"kind": read_door.COLD_TITLES})]
        found = settled(judge(mcp(worker), mcp(engine), (left, kept), recall=True, lets_go=lambda _name: True), moved=False, marked=True, again=False)
        bad = forbidding(found.verdict, found.classes)
        seen[found.verdict, bool(bad), asks_again(found)] += 1
        if bad and shown < 2:
            shown += 1
            print("Y1-same-saves signed", signed, "room", room, found.verdict, bad[:6], "| omitted", worker.get("omitted"), engine.get("omitted"))
    print("Y1-same-saves signed", signed, dict(seen))
