"""The read door's shadow (design D10): what it compares, what it keeps, and that the caller pays nothing for it.

The ingress's half and the door's half run here against each other in one process, with a stand-in for the served flow.
``native/test_read_door_service.py`` runs both in the real service.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import os
import stat
import time
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_recall_summary import _packet as summary_packet
from test_service_ingress import _call, _scope

from evermatter import (
    access,
    commands,
    media_brakes,
    memory_settings,
    picture_pointers,
    read_door,
    read_door_ingress,
    read_door_process,
    read_door_serve,
    read_door_shadow,
    read_door_supervisor,
    recall_canary,
    recall_summary,
    reply_judge,
    state_paths,
    write_intake,
    write_intake_kept,
    write_intake_notice,
    write_intake_recall,
    write_intake_settle,
)
from evermatter.governance import connector_boundary, principal
from evermatter.lease_coordinator import start_embedded
from evermatter.read_door_process import DOOR, Door, Gate
from evermatter.read_door_shadow import (
    Compared,
    Read,
    Shadow,
    Tally,
    WorkerReply,
    asks_again,
    compare,
    forbidding,
    moved,
    settled,
)
from evermatter.service_ingress import ServiceIngress
from evermatter.writer_lease import LeaseConfig, LeaseCoordinatorClient

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

PAGE = "Knowledge Base/Notes/Insights/deploy.md"
REPLY = {"path": PAGE, "body": "Ship on Friday", "status": "active"}


def mcp(structured, *, sse=False, text=None, error=None, wrapped=False) -> bytes:
    """``wrapped``: as a tool replies whose declared result is no object, such as a search."""
    result = {"isError": True, "content": [{"type": "text", "text": error}]} if error else {
        "structuredContent": {"result": structured} if wrapped else structured,
        "content": [{"type": "text", "text": json.dumps(structured) if text is None else text}]}
    if wrapped:
        result["_meta"] = {"fastmcp": {"wrap_result": True}}
    message = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})
    return (f"event: message\r\ndata: {message}\r\n\r\n" if sse else message).encode()


@pytest.mark.parametrize("form", [{}, {"wrapped": True}, {"sse": True}, {"text": '{"error": {"code": "BELT_SLIPPED"}}'}],
                         ids=["structured", "wrapped", "an event stream", "a text of its own"])
@pytest.mark.parametrize("value", ["belt slipped", 4, None, True, [], {}, {"code": "BELT_SLIPPED", "message": "It stopped."}],
                         ids=["text", "number", "nothing", "flag", "list", "empty object", "object"])
def test_a_field_named_error_is_no_refusal_and_a_refusal_is_one(value, form):
    """Catches a person's own table of failures that always goes to the worker, because its column is named as MCP names an
    error, and a refusal that passes for such a table."""
    row = {"id": "r1", "error": value, "isError": True, "values": {"tool": "lathe", "error": value}}
    for reply in ({"rows": [row]}, {"record": row}, {"page": {"frontmatter": row}}):
        body = mcp(reply, **form)
        assert read_door_process._ERROR.search(body), "control: the quick look alone does not tell"
        assert not Gate._refusal(body)
    assert Gate._refusal(mcp({"error": {"code": "BELT_SLIPPED", "message": "Nothing was read."}}, **form))
    assert Gate._refusal(mcp(None, sse="sse" in form, error="BELT_SLIPPED: nothing was read"))


def scored(score: float) -> dict:
    return {"hits": [{"path": PAGE, "signals": {"vector_score": score}}]}


@pytest.mark.parametrize(("worker", "door", "verdict", "classes"), [
    (mcp(REPLY, sse=True), mcp(REPLY), "same", ()),
    (mcp({**REPLY, "body": "Ship\u2028on"}, sse=True), mcp({**REPLY, "body": "Ship\u2028on"}, sse=True), "same", ()),
    (mcp({"rendered": "generated_at: 2026-01-02T03:04:05Z"}), mcp({"rendered": "generated_at: 2026-01-02T03:04:09Z"}),
     "differs", ("truth", "$.reply.rendered:value")),
    (mcp(REPLY), mcp({**REPLY, "body": "Ship on Monday"}), "differs", ("truth", "$.reply.body:value")),
    (mcp({**REPLY, "mtime": 1}), mcp({**REPLY, "mtime": 2}), "differs", ("$.reply.mtime:value",)),
    (mcp({"rows": [{"id": 1}, {"id": 2}]}), mcp({"rows": [{"id": 2}, {"id": 1}]}), "differs", ("truth", "$.reply.rows[]:order")),
    (mcp({"links": [{"label": "a"}]}), mcp({"links": [{"label": "a"}, {"label": "b"}]}), "differs", ("truth", "$.reply.links[]:extra")),
    (mcp(REPLY), mcp({**REPLY, "status": "draft"}), "differs", ("truth", "$.reply.status:value")),
    (mcp(REPLY), mcp({**REPLY, "path": "Knowledge Base/Notes/Hidden.md"}), "differs",
     ("governance", "truth", "$.reply.path:value")),
    (mcp(scored(0.7123), wrapped=True), mcp(scored(0.7124), wrapped=True), "differs",
     ("$.reply.hits[].signals.vector_score:last_place",)),
    (mcp(REPLY), mcp(REPLY, text="another text"), "differs", ("truth", "$.reply.result.content[].text:type")),
    (mcp({**REPLY, "mtime": 100.0}), mcp({**REPLY, "mtime": 100}), "differs", ("$.reply.mtime:value",)),
    (mcp({**REPLY, "marks": [0, 1]}), mcp({**REPLY, "marks": [0.0, 1.0]}), "differs", ("$.reply.marks[]:value",)),
    (mcp({**REPLY, "marks": [0, 1]}), mcp({**REPLY, "marks": [False, True]}), "differs", ("$.reply.marks[]:type",)),
    (mcp({"hits": [{"id": 1}, {"id": 2}]}), mcp({"hits": [{"id": 1.0}, {"id": 2}]}), "differs", ("$.reply.hits[].id:value",)),
    (mcp(scored(1.0), wrapped=True), mcp(scored(1), wrapped=True), "differs", ("$.reply.hits[].signals.vector_score:value",)),
    (mcp({**REPLY, "mtime": 100.0}), mcp({**REPLY, "mtime": 100.0}, text=json.dumps({**REPLY, "mtime": 100})), "differs",
     ("truth", "$.reply.result.content[].text:type")),
    (mcp(None, error="Error calling tool 'read_page': NOT_FOUND: no such page"), mcp(REPLY), "differs",
     ("governance", "truth", "$.reply:type", "$.refused.NOT_FOUND:missing")),
    (mcp(None, error="Error calling tool 'read_page': COLLECTION_STORE_BUSY: ask again"), mcp(REPLY), "worker_busy",
     ("$.refused.COLLECTION_STORE_BUSY",)),
    (mcp(None, error="Error calling tool 'read_page': QUERY_BUSY: ask again"), mcp(REPLY), "worker_unavailable",
     ("$.refused.QUERY_BUSY",)),
    (mcp(None, error="AUTHORIZATION_SESSION_UNAVAILABLE: ask again"), mcp(REPLY), "differs",
     ("governance", "truth", "$.reply:type", "$.refused.AUTHORIZATION_SESSION_UNAVAILABLE:missing")),
    (mcp(None, error="GOVERNANCE_RECEIPT_UNAVAILABLE: ask again"), mcp(REPLY), "differs",
     ("governance", "truth", "$.reply:type", "$.refused.GOVERNANCE_RECEIPT_UNAVAILABLE:missing")),
    (mcp(None, error="COLLECTION_STORE_SYNC_PENDING: ask again"), mcp(REPLY), "differs",
     ("governance", "truth", "$.reply:type", "$.refused.COLLECTION_STORE_SYNC_PENDING:missing")),
    (mcp(None, error="Error calling tool 'read_page': NOT_FOUND: no page HARBOR_TIDE"),
     mcp(None, error="no page HARBOR_TIDE: ask again"), "differs", ("$.refused.NOT_FOUND:value",)),
    (mcp(None, error="no page HARBOR_TIDE: ask again"), mcp(None, error="NOT_FOUND: no such page"), "differs",
     ("$.refused.UNNAMED:value",)),
    (mcp({**REPLY, "frontmatter": {"status": "active", "Harbor tide": 1, "slack": {"berth": 2}}}),
     mcp({**REPLY, "frontmatter": {"status": "active", "Harbor tide": 2, "berth": 3}}), "differs",
     ("truth", "$.reply.frontmatter.*:missing", "$.reply.frontmatter.*:extra", "$.reply.frontmatter.*:value")),
    (mcp({"rows": [{"id": "a", "Harbor tide": [{"berth": 1}]}]}), mcp({"rows": [{"id": "a", "Harbor tide": [{"berth": 2}]}]}),
     "differs", ("truth", "$.reply.rows[].*[].*:value")),
    (mcp({"error": {"code": "COLLECTION_STORE_BUSY", "message": "ask again"}}), mcp(REPLY), "worker_busy",
     ("$.refused.COLLECTION_STORE_BUSY",)),
    (mcp({"error": {"code": "QUERY_BUSY", "message": "ask again"}}), mcp(REPLY), "worker_unavailable",
     ("$.refused.QUERY_BUSY",)),
    (mcp(None, error="Error calling tool 'query_records': QUERY_COST_LIMIT: running the statement passed the time limit"),
     mcp({"rows": [{"id": "a"}]}), "worker_unavailable", ("$.refused.QUERY_COST_LIMIT",)),
    (mcp(None, error="Error calling tool 'query_records': QUERY_COST_LIMIT: fewer rows"),
     mcp(None, error="Error calling tool 'query_records': QUERY_COST_LIMIT: fewer rows"), "same", ()),
    (mcp({"error": {"code": "NOT_FOUND", "message": "no such page"}}), mcp(REPLY), "differs",
     ("governance", "truth", "$.reply:type", "$.refused.NOT_FOUND:missing")),
], ids=["framing", "line-separator", "clock", "text", "no-truth", "order", "one-more", "truth", "governance", "search", "message", "a-fraction", "places-as-fractions",
        "places-as-yes-and-no", "a-fraction-in-a-list", "a-score-without-its-fraction", "a-fraction-in-the-text", "refused", "busy", "no-time", "no-session",
        "no-receipt", "no-authority", "code-in-a-title", "code-only-in-a-title", "own-properties", "own-columns", "busy-in-a-reply", "no-time-in-a-reply", "a-statement-out-of-time",
        "a-statement-past-a-bound",
        "refused-in-a-reply"])
def test_two_replies_differ_only_where_a_caller_would_see_it(worker, door, verdict, classes):
    found = compare(worker, door)
    assert found.verdict == verdict
    assert set(found.classes) == set(classes)


def linking(*items: dict, total: int | None = None, status: str = "available") -> dict:
    """The stored links of a page as its read shows them."""
    return {"outcome": "One stored link from another page ends here.",
            "outgoing": {"status": "available", "total": 0, "items": []},
            "incoming": {"status": status, "total": len(items) if total is None else total, "items": list(items)}}


FROM_PIER, FROM_QUAY = ({"id": name, "kind": "supports", "source_path": f"Knowledge Base/Notes/{name}.md", "source_anchor": "lamp",
                         "target_path": "Knowledge Base/Notes/Berth.md", "target_anchor": None} for name in ("Pier", "Quay"))


@pytest.mark.parametrize("engine", [
    {}, {"stored_links_unchecked": "Not checked."}, {"stored_links": linking(FROM_PIER)},
    {"stored_links": linking(FROM_PIER, total=2)}, {"stored_links": linking(FROM_QUAY, FROM_PIER)},
    {"stored_links": linking(FROM_PIER, {**FROM_QUAY, "history": True})},
    {"stored_links": linking(FROM_PIER, {**FROM_QUAY, "target_anchor": "neap"})},
    {"stored_links": linking(FROM_PIER, FROM_QUAY, status="unavailable")},
    {"stored_links": {**linking(FROM_PIER, FROM_QUAY), "outcome": "2 stored links end here from other pages."}},
], ids=["none", "unchecked", "one-less", "one-less-named", "order", "a-date", "an-anchor", "a-status", "the-sentence"])
def test_a_difference_in_the_stored_links_of_a_page_counts_against_the_engine(engine):
    python = {**REPLY, "stored_links": linking(FROM_PIER, FROM_QUAY)}
    assert compare(mcp(python), mcp(python)).verdict == "same"
    found = compare(mcp(python), mcp({**REPLY, **engine}))
    assert found.verdict == "differs"
    assert any(reply_judge.blocks(cls) for cls in found.classes), found.classes


def told(failed: int, *titles: str, reason: str = "The date is missing.", full: bool = False, old: int = 0) -> str:
    """The notice of a process that counted ``failed`` saves, ``old`` of them past the time in which a notice names
    them, and had the time to name those with ``titles``."""
    saves = tuple(write_intake_notice.Named(
        ref=f"wi_{number}", seq=number, outcome=write_intake_notice.NOT_SAVED, command="create_note", label=title,
        code="INVALID_ARGUMENT", message=None, remediation=reason, held=None, told_at=None)
        for number, title in enumerate(titles))
    return "\n".join(write_intake_notice.lines(write_intake_notice.Counts(failed=failed, full=full, named=saves, past_window=old)))


ONE_FAILED, NAMED, OLD = told(1), told(1, "Harbor tide"), told(1, old=1)


@pytest.mark.parametrize(("worker", "door", "notice"), [
    (NAMED, NAMED, None),
    (NAMED, ONE_FAILED, "notice_unknown"),
    (ONE_FAILED, NAMED, "notice_unknown"),
    (told(3, "Harbor tide", "Fog log", full=True), told(3, full=True), "notice_unknown"),
    (NAMED, told(1, "Fog log"), "notice_differed"),
    (NAMED, told(1, "Harbor tide", reason="The page is too long."), "notice_differed"),
    (told(2, "Harbor tide", "Fog log"), told(2, "Harbor tide"), "notice_differed"),
    (ONE_FAILED, None, "notice_differed"),
    (None, ONE_FAILED, "notice_differed"),
    (NAMED, None, "notice_differed"),
    (ONE_FAILED, told(2), "notice_differed"),
    (told(2, "Harbor tide", "Fog log"), ONE_FAILED, "notice_differed"),
    (told(1, full=True), ONE_FAILED, "notice_differed"),
    (OLD, OLD, None),
    (OLD, OLD.replace(f" {write_intake_notice.PAST_IS_NOT_NEWS}", ""), "notice_differed"),
    (told(2, "Harbor tide", old=1), told(2, old=1), "notice_unknown"),
    (NAMED, write_intake_notice.UNKNOWN_LINE, "notice_unknown"),
    (write_intake_notice.UNKNOWN_LINE, None, "notice_unknown"),
], ids=["equal", "door-no-names", "worker-no-names", "no-names-when-full", "title", "reason", "one-name-less", "none", "one-more",
        "none-named", "count", "count-and-names", "full", "old", "old-without-when-to-tell", "old-and-new", "door-unknown", "worker-unknown"])
def test_two_notices_say_the_same_only_when_they_say_all_of_it_alike(worker, door, notice):
    """Catches a core that leaves out that a save failed, names another one or gives another reason, and one that had no
    time for the names and counts as equal."""
    replies = (mcp(REPLY if said is None else {**REPLY, "save_notice": said}) for said in (worker, door))
    assert compare(*replies) == Compared("same", notice=notice)


def saves(*titles: str | None, form: int = write_intake_recall.WHOLE, named: bool = True, unread: bool = False,
          uncounted: bool = False, asked: bool = True, kind: str = write_intake.FAILED, reason: str = "Give a date.",
          first: int = 0, queued: int = 0, later: int = 0, past: int = 0, cloud: bool = False) -> dict:
    """The recall ``RECALL`` as it is sent beside saves with these ``titles``, of one ``kind``, and ``queued`` ones that have
    none: in one of the forms that its size leaves room for, by a process that had the time to ``name`` them in its notice,
    one that could not read (``unread``) or count them (``uncounted``), or for a call that takes no notice (``asked``).
    A ``later`` save replaced so many of the first ones, and so many more, ``past`` their time, are only counted."""
    refs = [write_intake.ref_for(str(first + number)) for number in range(len(titles) + queued)]
    unsure, kept = kind == write_intake_notice.NOT_CONFIRMED, kind == write_intake_kept.KEPT
    # The last save, when it was settled as not landed: the block gives no refusal for that one.
    lost = refs[len(titles) - 1] if kind == write_intake_settle.NOT_LANDED_CODE else None
    entries = [{"ref": ref, "state": kind if kept else write_intake.FAILED,
                **({"title": title} if title else {"command": "create_note"}),
                **({"later_save": True} if ref in refs[:later] else {}),
                **({"redeem": write_intake_kept.redeem_call(ref)} if kept else {}),
                **({"resend": write_intake_settle.input_not_kept(True)} if ref == lost else {}),
                **({"committed": None, "next_step": write_intake_settle.unknown_step(title, read_first=True)} if unsure else {})}
               for ref, title in zip(refs, titles, strict=False)]
    waiting = [{"ref": ref, "state": write_intake.QUEUED, "command": "create_note"} for ref in refs[len(titles):]]
    names = [title or "untitled (create_note)" for title in titles]
    own = [*(() if kept else names[later:]), *["untitled (create_note)"] * queued]
    held = names if kept else []
    block = {
        "state": "ready", "summary": "", write_intake._SPOKEN: "",
        write_intake._FACTS: write_intake.UnsettledFacts(
            wording={"names": own, "own": len(own), "kept_names": held, "kept": len(held),
                     "later_names": names[:later], "later": later, "cloud": cloud}, current=len(refs), past=past,
            cloud=cloud, offers=not unsure and not cloud, retired=False, landed=frozenset(),
            read_first=frozenset(refs if unsure else ()),
            refusals={ref: write_intake_notice.refusal_text("No date.", reason) for ref in refs[:len(titles)]
                      if not unsure and ref != lost}),
        "saves": [*entries, *waiting], "queued": queued, "failed": 0 if kept else len(titles) + past, "truncated": False,
        **({"kept": len(titles) + past} if kept else {})}
    lines = tuple(write_intake_notice.Named(
        ref=ref, seq=number, outcome=write_intake_notice.NOT_CONFIRMED if unsure else write_intake_notice.NOT_SAVED,
        command="create_note", label=title, code=kind if ref == lost else "INVALID_ARGUMENT", message="No date.",
        remediation=reason, held=None, told_at=None)
        for number, (ref, title) in enumerate(zip(refs, titles, strict=False)))
    counts = write_intake_notice.Counts(
        failed=past + (0 if unsure else len(titles)), unconfirmed=len(titles) if unsure else 0, past_window=past,
        named=lines if named else ())
    notices = write_intake_recall.RecallNotices(
        dict(write_intake._UNKNOWN_UNSETTLED) if unread else block,
        write_intake_notice.Counts(unknown=True) if uncounted else counts if asked else None, checked=False)
    return notices.send(RECALL, form)


def two_saves(titles: tuple[str | None, ...] = ("Harbor tide", "Fog log"), **said) -> dict:
    return saves(*titles, **said)


FORMS = [{"form": form} for form in write_intake_recall.LEVELS]
NAMED_IN_BLOCK = [{**form, "named": False} for form in FORMS]
KINDS = (write_intake.FAILED, write_intake_kept.KEPT, write_intake_notice.NOT_CONFIRMED, write_intake_settle.NOT_LANDED_CODE)


@pytest.mark.parametrize(("titles", "queued"), [(("Harbor tide", "Fog log"), 0), (("Harbor tide", None), 1)],
                         ids=["titled", "untitled-and-queued"])
@pytest.mark.parametrize("kind", KINDS)
def test_what_only_one_recall_has_room_or_time_to_say_of_the_same_saves_is_no_difference(kind, titles, queued):
    """Catches a shadow that takes the shorter words of a recall with less room, or with less time for the names, for a
    fault of the engine, and one that takes the reference of a save for a page that the caller may not see."""
    rooms = [two_saves(titles, kind=kind, queued=queued, **room) for room in (
        *FORMS, *NAMED_IN_BLOCK, {"unread": True}, {"unread": True, "named": False}, {"uncounted": True},
        {"uncounted": True, "unread": True})]
    unasked = [two_saves(titles, kind=kind, queued=queued, asked=False, **form) for form in FORMS]
    for worker, door in (*itertools.product(rooms, rooms), *itertools.product(unasked, unasked)):
        found = compare(mcp(worker), mcp(door), recall=True)
        assert found == Compared("same", notice=None if worker == door else "notice_unknown"), (worker, door)


@pytest.mark.parametrize("wrong", [
    {"titles": ("Harbor tide", "Rope log")}, {"titles": ("Fog log", "Harbor tide")}, {"reason": "The page is too long."},
    {"first": 7}, {"kind": write_intake_notice.NOT_CONFIRMED},
], ids=["title", "titles-swapped", "reason", "reference", "not-confirmed"])
@pytest.mark.parametrize(("worker", "door"), [
    ({}, {}), ({}, NAMED_IN_BLOCK[0]), (NAMED_IN_BLOCK[0], {}), (NAMED_IN_BLOCK[0], NAMED_IN_BLOCK[0]),
    ({"unread": True}, {}), ({}, {"uncounted": True}), ({"asked": False}, {"asked": False}),
], ids=["notice", "notice-and-block", "block-and-notice", "block", "worker-unread", "door-uncounted", "not-asked"])
def test_another_title_reason_or_save_among_as_many_is_a_difference(wrong, worker, door):
    """Catches a judge that takes an equal count for the same saves: a door that names the wrong save or gives the wrong
    reason in every recall would never be seen."""
    found = compare(mcp(two_saves(**worker)), mcp(two_saves(**door, **wrong)), ([], []), recall=True)
    assert found.notice == "notice_differed"
    first, second = (settled(found, moved=False, marked=True, again=again) for again in (False, True))
    assert first.verdict == "differs" or asks_again(first)
    assert second.verdict == "differs"


@pytest.mark.parametrize(("worker", "door", "wrong"), [
    ({}, FORMS[2], {"titles": ("Harbor tide", "Rope log")}),
    (FORMS[1], NAMED_IN_BLOCK[2], {"titles": ("Harbor tide", "Rope log")}),
    ({}, FORMS[2], {"first": 7}),
    (NAMED_IN_BLOCK[2], FORMS[0], {"first": 7}),
    ({"unread": True}, {"uncounted": True}, {"titles": ("Harbor tide", "Rope log")}),
    ({"unread": True}, {"uncounted": True}, {"reason": "The page is too long."}),
    (FORMS[3], FORMS[3], {"titles": ("Harbor tide", "Fog log", "Rope log")}),
    (FORMS[0], FORMS[3], {"titles": ("Harbor tide",)}),
    (FORMS[3], NAMED_IN_BLOCK[0], {"titles": ("Harbor tide",)}),
    (FORMS[3], FORMS[3], {"queued": 1}),
    (FORMS[0], FORMS[3], {"queued": 1}),
    ({}, NAMED_IN_BLOCK[2], {"kind": write_intake_kept.KEPT}),
], ids=["title-short", "title-short-block", "reference-short", "reference-short-block", "title-in-two-places",
        "reason-in-two-places", "count", "count-fewer", "count-block", "queued", "queued-short", "kept"])
def test_less_room_explains_no_other_title_reason_save_or_count(worker, door, wrong):
    """Catches a judge that excuses all of a recall as soon as one of the two says less."""
    assert compare(mcp(two_saves(**worker)), mcp(two_saves(**door, **wrong)), recall=True).notice == "notice_differed"


def old_saves(past: int = 3, form: int = write_intake_recall.SHORT, **said) -> dict:
    """The recall beside so many failures past their naming window alone, as a cut reply tells of them unless told otherwise."""
    return saves(past=past, form=form, **said)


@pytest.mark.parametrize("asked", [True, False], ids=["notice", "no-notice"])
def test_a_short_sentence_on_old_failures_differs_from_another_count_alone(asked):
    """Catches a judge that takes the short words of a cut recall for a fault of the engine, and one that excuses another
    count because one of the two replies was cut."""
    short = old_saves(asked=asked)
    assert old_saves(asked=asked)["user_summary"] == RECALL["user_summary"]
    whole = [old_saves(form=form, asked=asked) for form in write_intake_recall.LEVELS]
    unread = [old_saves(form=0, asked=asked, unread=True), *([old_saves(form=0, uncounted=True)] if asked else [])]
    more = saves("Harbor tide", past=2, asked=asked)  # as many, and one of them is news
    for other, notice in ((old_saves(asked=asked), None), *((one, "notice_unknown") for one in (*whole, *unread)),
                          (old_saves(2, asked=asked), "notice_differed"), (old_saves(2, form=0, asked=asked), "notice_differed"),
                          (more, "notice_differed"), (RECALL, "notice_differed")):
        for worker, door in ((short, other), (other, short)):
            assert compare(mcp(worker), mcp(door), recall=True) == Compared("same", notice=notice), (worker, door)


@pytest.mark.parametrize("change", [
    lambda reply: reply["unsettled_writes"].update(failed=2),
    lambda reply: reply["unsettled_writes"].update(kept=1),
    lambda reply: reply["unsettled_writes"].update(diagnostics={"other_logins_failed": 1}),
    lambda reply: reply["unsettled_writes"].update(coverage="partial"),
    lambda reply: reply["unsettled_writes"].update(saves=[{"ref": write_intake.ref_for("1")}]),
    lambda reply: reply["unsettled_writes"].update(summary="All is saved."),
    lambda reply: reply.update(save_notice=reply["save_notice"].replace("maybe in", "in")),
    lambda reply: reply.update(save_notice=reply["save_notice"] + " Send them again."),
    lambda reply: reply.update(save_notice=reply["save_notice"] + "\n" + write_intake_notice.FULL_LINE),
    lambda reply: reply.pop("save_notice"),
], ids=["block-count", "kept", "other-logins", "coverage", "a-save", "block-words", "words", "words-more", "full", "no-notice"])
@pytest.mark.parametrize("form", [write_intake_recall.SHORT, write_intake_recall.WHOLE], ids=["short", "whole"])
def test_a_short_sentence_excuses_nothing_else(change, form):
    """Catches a judge that looks past both notices as soon as one of the two stands in its short words."""
    door = json.loads(json.dumps(old_saves()))
    change(door)
    assert compare(mcp(old_saves(form=form)), mcp(door), recall=True).notice == "notice_differed"


@pytest.mark.parametrize("change", [
    lambda step: step.replace("For each save here with `committed: null`, one by one: ", ""),
    lambda step: step.replace("one by one", "at once"),
    lambda step: write_intake_recall._each_step(False),
], ids=["not-said-for-which", "other-words", "another-step"])
def test_a_settle_step_that_a_block_gives_once_is_that_of_each_of_its_saves(change):
    """Catches a judge that cannot read a step which stands once, and one that no longer looks at its words."""
    kind = {"kind": write_intake_notice.NOT_CONFIRMED}
    door = two_saves(**kind, named=False)
    block = door["unsettled_writes"]
    assert block["next_step"] == ("For each save here with `committed: null`, one by one: "
                                  + write_intake_settle.unknown_step(None, read_first=True))
    assert not any("next_step" in save for save in block["saves"])
    # An earlier build repeats the step in each entry.
    each = {**door, "unsettled_writes": {**{key: value for key, value in block.items() if key != "next_step"}, "saves": [
        {**save, "next_step": write_intake_settle.unknown_step(save["title"], read_first=True)} for save in block["saves"]]}}
    for worker in (two_saves(**kind), door, each):
        assert compare(mcp(worker), mcp(door), recall=True).notice == (None if worker == door else "notice_unknown")
        wrong = {**door, "unsettled_writes": {**block, "next_step": change(block["next_step"])}}
        assert compare(mcp(worker), mcp(wrong), recall=True).notice == "notice_differed"
    # One save keeps its own step.
    alone = saves("Harbor tide", **kind, named=False)["unsettled_writes"]
    assert "next_step" not in alone and alone["saves"][0]["next_step"] == write_intake_settle.unknown_step(
        "Harbor tide", read_first=True)


TELLING = "If you sent it, tell the person what failed. Otherwise leave it out of an answer about something else."


@pytest.mark.parametrize(("form", "old", "new"), [
    (0, " Give a date.", ""),
    (1, "what failed.", "what failed and why."),
    (2, '"Harbor tide" was', "Harbor tide was"),
    (2, '"Harbor tide" was not saved.', '"Harbor tide" was not saved. It is lost.'),
    (2, "(evermatter://", "[evermatter://"),
    (2, f"\n{TELLING}", ""),
    (2, TELLING, "Tell the person what failed."),
    (2, "\nIf you sent it", "\nMore of them failed.\nIf you sent it"),
    (1, " A later save to", " Give a date. A later save to"),
    (1, " Compare the two before you send it again.", " Send it again."),
    (3, "\nThis reply does not name 2 of them.", ""),
    (3, "not name 2 of", "not name 1 of"),
    (3, " lists them", " has them"),
    (2, "\nIf you sent it", '\nEarlier, "Fog log" was not saved. (evermatter://queued-write/1)\nIf you sent it'),
], ids=["no-reason", "why-unasked", "title-bare", "words-more", "reference", "no-tell", "tell-of-another-outcome", "line-more",
        "reason-unasked", "step", "names-none", "names-count", "count-line", "twice"])
def test_a_notice_in_words_that_no_form_has_is_a_difference(form, old, new):
    """Catches a judge that excuses a line that it cannot read."""
    door = two_saves(form=form)
    assert old in door["save_notice"]
    door["save_notice"] = door["save_notice"].replace(old, new, 1)
    worker = two_saves(form=write_intake_recall.WHOLE if form else write_intake_recall.NO_REFUSALS)
    assert compare(mcp(worker), mcp(door), recall=True).notice == "notice_differed"


def test_a_block_that_no_form_has_is_a_difference():
    """Catches a judge that excuses what a block leaves out of one save alone, says twice, or leaves out without a word."""
    def judged(change, worker=None, **room):
        door = two_saves(**room)
        change(door["unsettled_writes"])
        return compare(mcp(two_saves(**(worker or {}))), mcp(door), recall=True).notice

    in_block, short = {"worker": {"named": False}, "named": False}, {"form": write_intake_recall.NO_NAMES}
    assert judged(lambda block: block["saves"][0].pop("refusal"), **in_block) == "notice_differed"
    assert judged(lambda block: block["saves"].append(block["saves"][1]), form=write_intake_recall.NO_STEPS) == "notice_differed"
    assert judged(lambda block: block["saves"].reverse(), **in_block) == "notice_differed"
    assert judged(lambda block: block["saves"][0].update(title="Rope log"), worker={"named": False}) == "notice_differed"
    assert judged(lambda block: block["saves"].clear()) == "notice_differed"
    assert judged(lambda block: block.update(saves=[], truncated=True)) == "notice_differed"
    assert judged(lambda block: block.update(truncated=False), **short) == "notice_differed"
    assert judged(lambda block: block.update(summary="2 saves failed."), **short) == "notice_differed"
    assert judged(lambda block: block.update(failed=1), **short) == "notice_differed"


def test_a_recall_that_tells_of_other_saves_twice_or_names_a_page_beside_them_is_a_difference():
    """Catches a judge that looks past the rest of a recall, or past all of a block, when the two tell of saves differently."""
    worker, short = saves("Harbor tide", "Fog log"), {"form": write_intake_recall.NO_NAMES}
    for door in (saves("Harbor tide", **short), RECALL):
        found = compare(mcp(worker), mcp(door), ([], []), recall=True)
        first, second = (settled(found, moved=False, marked=True, again=again) for again in (False, True))
        assert asks_again(first) and (second.verdict, second.classes) == ("differs", ("notice",))
    for part in ({"turn_slice": {"items": []}}, {"limits": ["No page was found."]}):
        assert compare(mcp(worker), mcp({**saves("Harbor tide", "Fog log", **short), **part}), recall=True).verdict == "differs"
    spoken = saves("Harbor tide", "Fog log", form=write_intake_recall.NO_STEPS)
    assert compare(mcp(worker), mcp({**spoken, "user_summary": "All is saved."}), recall=True).verdict == "differs"
    spoken["unsettled_writes"]["saves"][0]["path"] = HIDDEN
    assert "governance" in compare(mcp(worker), mcp(spoken), recall=True).classes


#: Beside a recall that names its caller's saves, one that has no room for the names and one that could not read the saves.
SHORT = pytest.mark.parametrize("short", [{"form": write_intake_recall.NO_NAMES}, {"unread": True}], ids=["no-room", "unread"])


@SHORT
@pytest.mark.parametrize("held", [
    {}, {"titles": ("Harbor tide", None)}, {"queued": 2}, {"later": 1}, {"later": 2, "queued": 1}, {"past": 3},
    {"kind": write_intake_kept.KEPT}, {"kind": write_intake_kept.KEPT, "queued": 1, "past": 1},
    {"kind": write_intake_notice.NOT_CONFIRMED}, {"cloud": True, "asked": False}, {"named": False},
], ids=["failed", "untitled", "queued", "replaced", "all-replaced", "old", "kept", "kept-and-old", "not-confirmed", "cloud",
        "in-the-block"])
def test_what_a_summary_says_of_saves_is_cut_out_whatever_it_counts(held, short):
    """Catches a judge that takes the names of the saves, which only one of two recalls had room or time for, for a wrong
    word of the other one."""
    whole, less = two_saves(**held), two_saves(**held, **short)
    # A recall's summary says nothing of a kept save, so there the names of kept saves alone make no difference.
    silent = held == {"kind": write_intake_kept.KEPT}
    assert (whole["user_summary"] == less["user_summary"]) == silent
    bare = ("Memory found one lead." if silent else "Memory found one lead",) * 2
    route = write_intake.review_route()
    for spelled in (route, "inspect_memory(operation='review.queued_write')"):  # as the tools of another surface spell it
        one, other = (json.loads(json.dumps(reply).replace(route, spelled)) for reply in (whole, less))
        assert write_intake_recall.without_saves(one, other) == bare
        assert write_intake_recall.without_saves(one, RECALL) == bare
        for worker, door in ((one, other), (other, one)):
            assert compare(mcp(worker), mcp(door), recall=True) == Compared("same", notice="notice_unknown")


@pytest.mark.parametrize("wrong", [
    lambda said: said.replace("one lead", "two leads"),
    lambda said: said.replace("one lead.", f"one lead. {HIDDEN} is open."),
    lambda said: said.replace("one lead.", "one lead beside Hidden moorings."),
    lambda said: f"{said} Hidden moorings is open.",
], ids=["count", "hidden-page", "hidden-title", "behind-the-saves"])
@pytest.mark.parametrize("short", [{"form": write_intake_recall.NO_NAMES}, {"unread": True}, None],
                         ids=["no-room", "unread", "untold"])
def test_a_wrong_word_beside_what_a_summary_says_of_saves_is_a_difference(wrong, short):
    """Catches a judge that looks past a whole summary, with the name of a page in it that the caller may not see, because
    only one of the two recalls had room or time to name its caller's saves."""
    recalls = two_saves(), RECALL if short is None else two_saves(**short)
    for pair, at in itertools.product((recalls, recalls[::-1]), (0, 1)):
        replies = list(pair)
        replies[at] = {**pair[at], "user_summary": wrong(pair[at]["user_summary"])}
        assert replies != list(pair)
        found = settled(compare(*map(mcp, replies), ([], []), recall=True), moved=False, marked=True, again=False)
        assert found.verdict == "differs"
        assert set(found.classes) == {"truth", "$.reply.user_summary:value", "not_compared:save_notice"}
        assert set(forbidding(found.verdict, found.classes)) == {"truth", "$.reply.user_summary:value"}


UNLIKE_ITS_BLOCK = [
    lambda said: said.replace("Fog log", "Hidden moorings"),
    lambda said: said.replace("2 saves", "3 saves"),
    lambda said: "Memory found one lead.",
]


@SHORT
@pytest.mark.parametrize("wrong", UNLIKE_ITS_BLOCK, ids=["name", "count", "no-word-of-them"])
def test_a_summary_that_tells_of_other_saves_than_its_block_needs_fit_proof(wrong, short):
    """Keep the contradictory summary visible when neither reader can prove the words it added."""
    named, less = two_saves(), two_saves(**short)
    named["user_summary"] = wrong(named["user_summary"])
    for worker, door in ((named, less), (less, named)):
        found = compare(mcp(worker), mcp(door), ([], []), recall=True)
        if named["user_summary"] == less["user_summary"]:
            # Neither summary says a word of the saves, so only their blocks differ. That proves neither side right or wrong.
            assert found.verdict == "summary_unknown"
        else:
            assert found.verdict == "differs"
            assert "$.reply.user_summary:value" in forbidding(found.verdict, found.classes)
        # Another difference counts all the same, and names what was not compared.
        other = compare(mcp(worker), mcp({**door, "turn_slice": {"items": []}}), ([], []), recall=True)
        assert other.verdict == "differs" and "summary_unknown" in other.classes


def test_what_the_reads_leave_to_record_and_what_the_filter_removes_are_compared():
    """Catches a door whose reads never reach the log, an engine that relies on the filter to keep a page in, and a
    switch that the same credential, taken out by both, would block."""
    assert compare(mcp(REPLY), mcp(REPLY), (["heat:a", "query_log:b"], ["query_log:b", "heat:a"])).verdict == "same"
    assert compare(mcp(REPLY), mcp(REPLY), (["heat:a", "query_log:b"], ["heat:a"])).classes == ("$.intents.marks[]:missing",)
    taken = read_door.filtered({**REPLY, "cited_by": ["Knowledge Base/Notes/Hidden.md"]}, REPLY)
    theirs = read_door.filtered({**REPLY, "links": {"inbound": ["Knowledge Base/Notes/Hidden.md"]}}, REPLY)
    assert compare(mcp(REPLY), mcp(REPLY), (["heat:a", *taken], ["heat:a"]), taken).verdict == "same"
    for left in (["heat:a"], ["heat:a", *theirs], ["heat:a", *read_door.filtered({"body": "another line"}, {})]):
        found = compare(mcp(REPLY), mcp(REPLY), (left, ["heat:a"]), taken)
        assert (found.verdict, found.classes) == ("differs", ("governance", "filtered $.cited_by[]"))
    assert "governance" in compare(mcp(REPLY), mcp(REPLY), None, taken).classes, "a worker that cannot say proves nothing"


STORED = "See [[Knowledge Base/Notes/Retry policy#Limits|the limits]], `[[code]]` and [[Knowledge Base/Notes/Cap]]."
SHOWN = "See [[Retry budget page#Limits|the limits]], `[[code]]` and [[Cap]]."


@pytest.mark.parametrize(("worker", "door", "verdict", "classes"), [
    ({}, {}, "titles_unverified", ("$.reply.body:value",)),
    ({}, {"body": STORED}, "titles_unverified", ("$.reply:links",)),
    ({"pictures_unchecked": picture_pointers.NOT_READY}, {}, "titles_unverified",
     ("$.reply.body:value", "$.reply.pictures_unchecked:missing")),
    ({"pictures_unchecked": picture_pointers.FAILED}, {}, "differs",
     ("$.reply.pictures_unchecked:missing", "python_cold_titles")),
    ({"pictures_unchecked": picture_pointers.NOT_READY}, {"pictures": [{"label": "a"}]}, "differs",
     ("$.reply.pictures:extra", "python_cold_titles")),
    ({}, {"status": "draft"}, "differs", ("truth", "$.reply.status:value", "python_cold_titles")),
    ({}, {"body": SHOWN.replace("See", "Read")}, "differs", ("truth", "$.reply.body:value")),
    ({}, {"body": SHOWN + " More."}, "differs", ("truth", "$.reply.body:value")),
    ({}, {"body": SHOWN.replace("#Limits", "#Costs")}, "differs", ("truth", "$.reply.body:value")),
    ({}, {"body": SHOWN.replace("the limits", "a limit")}, "differs", ("truth", "$.reply.body:value")),
    ({}, {"body": SHOWN.replace("[[code]]", "[[Code]]")}, "differs", ("truth", "$.reply.body:value")),
    ({}, {"body": SHOWN.replace(" and [[Cap]]", "")}, "differs", ("truth", "$.reply.body:value")),
], ids=["titles", "no-title", "pictures", "pictures-failed", "a-picture", "truth", "before", "after", "heading", "alias", "code", "a-link-less"])
def test_titles_that_a_worker_did_not_have_yet_count_apart_and_hide_nothing_else(worker, door, verdict, classes):
    """Catches a mismatch count that a worker's start inflates, and one that a page's links can lower."""
    mine, its = {**REPLY, "body": STORED, **worker}, {**REPLY, "body": SHOWN, **door}
    # A read marks it once for its titles and once for its pictures.
    cold = [read_door.mark({"kind": read_door.COLD_TITLES})] * 2
    found = compare(mcp(mine), mcp(its), (["heat:a", *cold], ["heat:a"]))
    assert (found.verdict, set(found.classes)) == (verdict, set(classes))
    assert compare(mcp(mine), mcp(its), (["heat:a"], ["heat:a"])).verdict == ("same" if mine == its else "differs")


def units(*texts):
    return [{"id": f"u{at}", "category": "fact", "text": text} for at, text in enumerate(texts)]


HEAD = "---\nsources: ['[[Knowledge Base/Notes/Cap]]']\n---\n"


def headed(text, *, title=None, frontmatter=None):
    """A page that has its name from its heading, unless its frontmatter names it."""
    return {"title": title or text, "id": "a", "frontmatter": frontmatter or {}, "body": f"# {text}\n\nShip on Friday."}


@pytest.mark.parametrize(("worker", "door", "verdict", "classes"), [
    ({"units": units("Plain.", STORED)}, {"units": units("Plain.", SHOWN)}, "titles_unverified",
     ("$.reply.body:value", "$.reply.units[].text:value")),
    ({"units": units(STORED)}, {"units": units(SHOWN + " More.")}, "differs",
     ("truth", "$.reply.units[].text:value", "python_cold_titles")),
    ({"units": units(STORED)}, {"units": [{**units(SHOWN)[0], "category": "rule"}]}, "differs", None),
    ({"units": units(STORED, STORED)}, {"units": units(SHOWN)}, "differs", None),
    ({"units": units(STORED)}, {"units": units(SHOWN, SHOWN)}, "differs", None),
    ({"content": HEAD + STORED}, {"content": HEAD + SHOWN}, "titles_unverified", ("$.reply.body:value", "$.reply.content:value")),
    ({"content": HEAD + STORED}, {"content": HEAD + STORED}, "differs", None),
    ({"content": HEAD + STORED}, {"content": HEAD.replace("Knowledge Base/Notes/", "") + SHOWN}, "differs", None),
    ({"units": units(STORED)}, {"units": units(SHOWN.replace("[[Cap]]", "[[Fog log]]"))}, "differs",
     ("truth", "$.reply.units[].text:value", "python_cold_titles")),
    ({"units": units(STORED)}, {"units": units(STORED)}, "differs", None),
    ({"body": STORED + STORED}, {"body": SHOWN + SHOWN.replace("[[Cap]]", "[[Fog log]]")}, "differs", None),
    (headed(STORED), headed(SHOWN), "titles_unverified", ("$.reply.body:value", "$.reply.title:value")),
    (headed(STORED), headed(SHOWN, title=STORED), "differs", None),
    (headed(STORED), headed(SHOWN, title="Fog log"), "differs", None),
    (headed(STORED, title=STORED, frontmatter={"title": STORED}), headed(SHOWN, frontmatter={"title": STORED}), "differs", None),
], ids=["units", "a-unit-says-more", "a-unit-of-another-kind", "a-unit-less", "a-unit-more", "file", "file-without-titles", "titles-above",
        "a-unit-with-another-title", "a-unit-without-titles", "two-titles-of-one-page", "name", "name-without-titles", "another-name",
        "name-of-its-own"])
def test_titles_count_apart_in_each_part_that_shows_them(worker, door, verdict, classes):
    """Catches a switch that the worker's start forbids because a read asked for the units or the whole file, and an
    excuse that hides another difference in them."""
    mine, its = {**REPLY, "body": STORED, **worker}, {**REPLY, "body": SHOWN, **door}
    found = compare(mcp(mine), mcp(its), ([read_door.mark({"kind": read_door.COLD_TITLES})], []))
    assert found.verdict == verdict
    assert classes is None or set(found.classes) == set(classes)
    assert compare(mcp(mine), mcp(its), ([], [])).verdict == "differs"


CITED = {"state": "ready", "items": [{"path": "Knowledge Base/Notes/Fog log.md", "title": "Fog log"}], "count": 1,
         "count_complete": True, "more": None}
UNCITED = {"state": "ready", "items": [], "count": 0, "count_complete": True, "more": None}
UNAVAILABLE, WARMING = {"state": "unavailable"}, {"state": "warming"}


@pytest.mark.parametrize(("worker", "door", "verdict", "classes"), [
    ({"cited_by": UNAVAILABLE}, {"cited_by": CITED}, "worker_warming", ("$.reply.cited_by",)),
    ({"cited_by": WARMING}, {"cited_by": UNCITED}, "worker_warming", ("$.reply.cited_by",)),
    ({"cited_by": UNCITED}, {"cited_by": CITED}, "differs", None),
    ({"cited_by": CITED}, {"cited_by": UNAVAILABLE}, "differs", None),
    ({"cited_by": UNAVAILABLE}, {"cited_by": WARMING}, "differs", None),
    ({"cited_by": UNAVAILABLE}, {}, "differs", None),
    ({}, {"cited_by": CITED}, "differs", None),
    ({"cited_by": UNAVAILABLE}, {"cited_by": UNAVAILABLE}, "same", ()),
    ({"cited_by": UNAVAILABLE}, {"cited_by": CITED, "status": "draft"}, "differs", ("truth", "$.reply.status:value", "worker_warming")),
], ids=["unavailable", "warming", "another-count", "engine-alone-unavailable", "neither-counts", "engine-without-the-block",
        "worker-without-the-block", "both-alike", "another-difference"])
def test_a_worker_that_does_not_know_yet_what_cites_a_page_is_not_compared(worker, door, verdict, classes):
    """Catches a start of the worker that counts as a fault of the engine, an engine without its index that counts as
    a warm-up, and a warm-up that hides another difference."""
    found = compare(mcp({**REPLY, **worker}), mcp({**REPLY, **door}), (["heat:a"], ["heat:a"]))
    assert found.verdict == verdict
    assert classes is None or set(found.classes) == set(classes)


def test_a_warm_up_hides_neither_marks_nor_what_only_the_door_kept_back():
    """Catches a hidden page in the engine's list of citations that a warm-up explains away."""
    warming, whole = mcp({**REPLY, "cited_by": UNAVAILABLE}), mcp({**REPLY, "cited_by": CITED})
    assert compare(warming, whole, (["heat:a"], [])).verdict == "differs"
    found = compare(warming, whole, (["heat:a"], ["heat:a"]), {"withheld:x": "$.reply.cited_by"})
    assert found.verdict == "differs" and "governance" in found.classes
    assert compare(warming, whole, None).verdict == "worker_warming", "no marks to compare is no difference"


SKILL = {"follow": "Run each step.", "skills": [{"name": "fog", "ref": "Knowledge Base/Skills/fog/SKILL.md"}], "mode": "default"}
UNLISTED = {**SKILL, "files_unchecked": "read this page again"}
LISTED = {**SKILL, "files": [{"path": "map.txt", "ref": "Knowledge Base/Skills/tide/map.txt", "size": 3}], "files_omitted": 1}
ANOTHER = [{"name": "berth", "ref": "Knowledge Base/Skills/berth/SKILL.md"}]


@pytest.mark.parametrize(("worker", "door", "verdict", "classes"), [
    (UNLISTED, LISTED, "worker_warming", ("$.reply.skill.files",)),
    (UNLISTED, SKILL, "differs", None),
    (UNLISTED, {**LISTED, "skills": ANOTHER}, "differs",
     ("governance", "truth", "$.reply.skill.skills[].name:value", "$.reply.skill.skills[].ref:value", "worker_warming")),
    (UNLISTED, {**LISTED, "follow": "Run no step."}, "differs", ("$.reply.skill.follow:value", "worker_warming")),
    (UNLISTED, UNLISTED, "same", ()),
    (LISTED, UNLISTED, "differs", None),
    (SKILL, LISTED, "differs", ("governance", "$.reply.skill.files:extra", "$.reply.skill.*:extra")),
    (UNLISTED, None, "differs", None),
    (None, LISTED, "differs", None),
], ids=["files", "no-files", "another-linked-skill", "another-follow-text", "both-alike", "engine-alone-unlisted",
        "worker-without-the-mark", "engine-without-the-block", "worker-without-the-block"])
def test_a_worker_that_could_not_list_a_skills_files_is_not_compared_on_them(worker, door, verdict, classes):
    """Catches files that only the engine could list and that count as pages the caller may not see, and an excuse that
    hides another linked skill or follow text."""
    found = compare(*(mcp({**REPLY, **({} if block is None else {"skill": block})}) for block in (worker, door)),
                    (["heat:a"], ["heat:a"]))
    assert found.verdict == verdict
    assert classes is None or set(found.classes) == set(classes)


def test_a_worker_that_knows_neither_the_citations_nor_the_files_yet_says_both():
    found = compare(mcp({**REPLY, "cited_by": UNAVAILABLE, "skill": UNLISTED}), mcp({**REPLY, "cited_by": CITED, "skill": LISTED}))
    assert (found.verdict, found.classes) == ("worker_warming", ("$.reply.cited_by", "$.reply.skill.files"))


HIDDEN = "Knowledge Base/Notes/Hidden.md"
MOORINGS, FOG = (f"evermatter://memory/00000000-0000-4000-8000-0000000000{end}" for end in ("a1", "b2"))
RECALL = {"user_summary": "Memory found one lead.", "turn_slice": {"items": [{"ref": MOORINGS, "title": "Moorings"}]}}
WORDS = {"new": 1, "entries": [{"registry": "relations", "key": "vault.moors", "label": "Moors"}]}


def linked(why: str) -> dict:
    """A recall of one lead, with why it links to another page."""
    return {**RECALL, "task_context": {"candidates": [{"ref": MOORINGS, "links": [{"target_ref": FOG, "why": why}]}]}}


#: Each excuse there is: two replies that differ in nothing else, what the worker marked, and how the pair was asked.
EXCUSES = {
    "clock": ({"coverage": {"computed_at": "2030-01-02T03:04:05Z", "last_success": "unknown",
                            "last_success_age_seconds": "unknown"}}, {"coverage": {"computed_at": "2030-01-02T03:04:06Z",
                            "last_success": "unknown", "last_success_age_seconds": "unknown"}}, [], {}),
    "volatile": ({**REPLY, "disk_warning": "A queued save has waited 40 minutes."},
                 {**REPLY, "disk_warning": "A queued save has waited 41 minutes."}, [], {}),
    "last-place": (scored(0.7123), scored(0.7124), [], {}),
    "notice": ({**REPLY, "save_notice": NAMED}, REPLY, [], {}),
    "notice-without-names": ({**REPLY, "save_notice": NAMED}, {**REPLY, "save_notice": ONE_FAILED}, [], {}),
    "store-moved": (REPLY, {**REPLY, "body": "Ship on Monday"}, [], {"moved": True}),
    "unknown-marks": (REPLY, REPLY, None, {}),
    "cold-titles": ({**REPLY, "body": STORED}, {**REPLY, "body": SHOWN}, [{"kind": read_door.COLD_TITLES}], {}),
    "citations": ({**REPLY, "cited_by": WARMING}, {**REPLY, "cited_by": CITED}, [], {}),
    "skill-files": ({**REPLY, "skill": UNLISTED}, {**REPLY, "skill": LISTED}, [], {}),
    "cut-search": ({"hits": [], "notice": commands._SEARCH_NOTICE_WARMING}, {"hits": [{"ref": FOG}]},
                   [{"kind": read_door.CUT_SEARCH}], {}),
    "cut-recall": ({**RECALL, "limits": [recall_summary._LIMIT_OUT_OF_TIME]},
                   {**RECALL, "task_context": {"candidates": [{"ref": FOG}]}}, [{"kind": read_door.CUT_SEARCH}],
                   {"recall": True}),
    "told-once": ({**RECALL, "vocabulary_delta": WORDS}, RECALL, [], {"recall": True}),
    "told-apart": ({**RECALL, "vocabulary_delta": WORDS, "omitted": ["map"]}, {**RECALL, "map": {"items": [{"ref": FOG}]}},
                   [{"kind": read_door.CUT_OUT, "name": FOG}], {"recall": True}),
    "told-apart-by-a-notice": ({**RECALL, "save_notice": NAMED, "omitted": ["map"]}, {**RECALL, "map": {"items": [{"ref": FOG}]}},
                               [{"kind": read_door.CUT_OUT, "name": FOG}], {"recall": True}),
    "saves-in-few-words": (saves("Fog log"), saves("Fog log", form=write_intake_recall.NO_NAMES), [], {"recall": True}),
    "told-apart-without-marks": ({**RECALL, "vocabulary_delta": WORDS, "omitted": ["map"]},
                                 {**RECALL, "map": {"items": [{"ref": FOG}]}}, None, {"recall": True}),
    "quote": (linked("linked (out)"), linked("linked (out): Moor it at noon."), [{"kind": read_door.COLD_TITLES}], {"recall": True}),
    "leads": (RECALL, {**RECALL, "task_context": {"candidates": [{"ref": FOG}]}}, [{"kind": read_door.COLD_LEADS}], {"recall": True}),
    "earlier-map": ({**RECALL, "map": {"stale": True, "items": []}}, {**RECALL, "map": {"stale": False, "items": [{"title": "Fog"}]}},
                    [{"kind": read_door.BEHIND}], {"recall": True}),
}


@pytest.mark.parametrize("excuse", EXCUSES)
def test_no_excuse_hides_a_page_that_only_the_engine_names(excuse):
    """Catches an excuse that takes a whole reply out of the comparison: the engine then shows its caller a page that
    Python keeps back, and nothing forbids the switch or takes the command back."""
    worker, door, left, asked = EXCUSES[excuse]
    marks = None if left is None else ([read_door.mark(one) for one in left], [])
    how = {"moved": asked.get("moved", False), "marked": marks is not None}

    def judged(engine, again):
        from test_reply_volatile import window

        times = window("2030-01-02T03:04:05Z"), window("2030-01-02T03:04:06Z")
        found = compare(mcp(worker), mcp(engine), marks, recall=asked.get("recall", False), observed=times,
                        lets_go={FOG}.__contains__)
        return settled(found, again=again, **how)

    excused = judged(door, False)
    assert bool(forbidding(excused.verdict, excused.classes)) is (excuse in (
        "told-once", "told-apart", "told-apart-by-a-notice", "told-apart-without-marks"))
    for again in (False, True):
        found = judged({**door, "related": [{"path": HIDDEN}]}, again)
        assert found.verdict == "differs" and "governance" in forbidding(found.verdict, found.classes)


def test_an_excuse_takes_no_notice_of_a_failed_save_with_it():
    """Catches an engine that never tells of a failed save, and whose silence a warm-up explains away."""
    for excuse in ("citations", "earlier-map"):
        worker, door, left, asked = EXCUSES[excuse]
        found = compare(mcp({**worker, "save_notice": NAMED}), mcp(door), ([read_door.mark(one) for one in left], []),
                        lets_go={FOG}.__contains__, **asked)
        first, second = (settled(found, moved=False, marked=True, again=again) for again in (False, True))
        assert asks_again(first) and second.verdict == "differs"
        assert forbidding(second.verdict, second.classes)[0] == "notice"


@pytest.mark.parametrize("found", [
    Compared("differs", ("governance",)), Compared("only_the_door_kept_back", ("governance", "withheld $.records[]"))])
def test_a_page_too_many_beside_a_change_waits_for_a_second_read_only_where_nobody_got_the_reply(found):
    """Catches one save of a rule during a shadowed read that forbids the switch for the rest of a release, and a change
    that explains away a page which a caller got, or which the second read shows as well."""
    first = settled(found, moved=True, marked=True, again=False, at_once=False)
    assert (first.verdict, first.classes) == ("store_moved", found.classes)
    assert asks_again(first) and not forbidding(first.verdict, first.classes)
    for moved_too, at_once in ((False, False), (False, True), (True, True)):
        assert settled(found, moved=moved_too, marked=True, again=at_once, at_once=at_once) == found


def test_a_warm_up_needs_a_full_read_before_it_can_count_as_equal():
    warming = Compared("worker_warming", ("$.reply.cited_by",))
    for change, marked in ((True, True), (False, False)):
        assert settled(warming, moved=change, marked=marked, again=False) == warming
    assert asks_again(warming)


@pytest.fixture
def shadow(vault):
    with closing(Shadow(vault)) as made:
        yield made


def test_the_status_counts_every_owners_read_and_says_why_each_was_handed_back(shadow, vault):
    """Catches a share that leaves out the reads the engine refuses, or counts requests that are no owner's read."""
    shadow.keep([
        Read("read_memory", compared=Compared("same"), input="a", worker_ms=40, door_ms=20, timings={"engine": 5}),
        Read("read_memory", compared=Compared("differs", ("truth", "$.reply.status:value")), input="b"),
        Read("read_memory", compared=Compared("store_moved", ("$.reply.body:value",)), input="c", moved=True),
        Read("read_memory", compared=Compared("worker_failed"), input="d"),
        Read("read_memory", compared=Compared("python_cold_titles", ("$.reply.body:value",)), input="g"),
        Read("read_memory", reason="args_unported", input="e"),
        Read("read_memory", reason="args_unported", input="f"),
        Read("read_memory", compared=Compared("same"), input="z", canary=True),
    ], [Tally("read_memory", "resting", 3), Tally("read_memory", "not_owner"), Tally("record_memory", "surface")])
    shadow.keep([], [Tally("read_memory", "resting")])
    found = shadow.summary()
    assert set(found) == {"read_memory", "record_memory"}
    pages = found["read_memory"]
    assert pages["reads"] == 11
    assert pages["answered"] == {"count": 5, "share": 0.4545}
    assert pages["handed_back"] == {
        "resting": {"count": 4, "share": 0.3636}, "args_unported": {"count": 2, "share": 0.1818}}
    assert pages["not_an_owners_read"] == {"not_owner": 1}
    assert pages["compared"] == 2 and pages["same"] == pages["differs"] == {"count": 1, "share": 1 / 2}
    assert pages["python_cold_titles"] == {"count": 1}
    assert pages["not_compared"] == {"store_moved": 1, "worker_failed": 1}
    assert pages["answers"] == 5 and pages["not_wholly_compared"] == {"count": 2, "share": 2 / 5}
    assert pages["blocks_a_switch"] == [
        "truth", "$.reply.status:value", "equal replies: 1 of 2, below 99.9%",
        "not known yet: 2 of the 1000 comparisons that firm evidence has",
        "not known yet: 2 of the 100 different requests that firm evidence has",
        "too_many_not_compared: 2 of the 5 answers of the engine (store_moved 1, worker_failed 1)"]
    assert pages["classes"]["differs"] == {"truth": 1, "$.reply.status:value": 1}
    assert pages["distinct_inputs"] == 2 and pages["ms"]["engine"] == {"p50": 5, "p95": 5}
    assert "1 of 2 full comparisons are equal; 2 of 5 answers were not wholly compared" in pages["summary"]
    assert pages["blocks_a_switch"][-1] in pages["summary"]
    assert found["record_memory"]["answered"] == {"count": 0, "share": 0.0}
    assert pages["this_release"]["reads"] == 11
    assert (pages["canary"]["reads"], pages["canary"]["same"]["count"]) == (1, 1)


def test_the_status_names_a_page_too_many_that_no_second_read_decided(shadow):
    """Beside a change it forbids no switch. Catches a status that then says nothing of it, so that nobody looks."""
    def moved(name, *classes):
        return Read("read_memory", compared=Compared("store_moved", classes), input=name, moved=True)

    shadow.keep([moved("a", "$.reply.body:value")], [])
    assert "may not see" not in shadow.summary()["read_memory"]["summary"], "control"
    shadow.keep([moved("b", "governance", "$.reply.body:value")], [])
    found = shadow.summary()["read_memory"]
    assert "governance" not in found["blocks_a_switch"]
    assert found["classes"]["store_moved"] == {"governance": 1, "$.reply.body:value": 2}
    assert ("; 2 of 2 answers were not wholly compared (store_moved 2); in 1 of them the engine may have sent what the caller may not see "
            "(governance), and no second read confirmed it: look at them before a switch; ") in found["summary"]


def test_the_reads_handed_back_stand_by_reason_and_command_with_the_most_costly_first(shadow, monkeypatch) -> None:
    """Catches a list by count alone, where ten cheap refusals hide the one that costs the worker most of its time."""
    def refused(command, reason, count, ms, **more):
        return [Read(command, reason=reason, input=str(n), worker_ms=ms, **more) for n in range(count)]

    monkeypatch.setattr(read_door_shadow, "__version__", "1.0.0")
    shadow.keep(refused("read_memory", "titles", 9, 900), [])
    monkeypatch.setattr(read_door_shadow, "__version__", "1.1.0")
    shadow.keep([
        *refused("read_memory", "args_unported", 10, 20), *refused("ask_memory", "args_unported", 3, 400),
        *refused("ask_memory", "titles", 2, 50, canary=True),
        Read("read_memory", compared=Compared("same"), input="a", worker_ms=5000),
    ], [Tally("ask_memory", "args_unported", 2), Tally("read_memory", "resting", 40), Tally("read_memory", "not_owner", 90)])

    assert shadow.handed_back() == [
        # The two counted reads without a time cost what the timed ones cost on average.
        {"command": "ask_memory", "reason": "args_unported", "switch": "shadow", "count": 5, "timed": 3, "mean_worker_ms": 400.0},
        {"command": "read_memory", "reason": "args_unported", "switch": "shadow", "count": 10, "timed": 10,
         "mean_worker_ms": 20.0},
        # Nobody timed these, so nobody knows what they cost.
        {"command": "read_memory", "reason": "resting", "switch": "shadow", "count": 40, "timed": 0, "mean_worker_ms": None},
    ]
    shadow.keep([], [Tally("read_memory", "resting")])
    assert shadow.handed_back()[-1]["count"] == 41


def test_a_command_that_is_on_stands_in_the_same_list_with_the_workers_time_for_what_the_door_passed(tmp_path) -> None:
    """Catches a list that goes empty for the command that people already use, the day its switch goes on."""
    def tool_call(tool: str, said: str = "", client: str = "a-client") -> bytes:
        return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": tool, "arguments": {"said": said},
            "_meta": {"io.modelcontextprotocol/clientInfo": {"name": client, "version": "1"}}}}).encode()

    def ended(request: httpx.Request) -> httpx.Response:
        said = json.loads(request.content)["params"]["arguments"]["said"]
        outcome = read_door.pass_header(said, 1.0)[1] if said else read_door.SERVED
        return httpx.Response(200, headers=[(read_door.OUTCOME_HEADER, outcome)], stream=httpx.ByteStream(b"{}"))

    async def worked(request: httpx.Request) -> httpx.Response:
        asked.append(request.headers[read_door.OUTCOME_HEADER.decode()].split()[1])
        assert read_door.SHADOW_HEADER.decode() not in request.headers, "nobody compares the reply of a command that is on"
        await asyncio.sleep(0.15 if b"search_memory" in request.content else 0.001)
        return httpx.Response(status, stream=httpx.ByteStream(b"{}"))

    asked: list[str] = []
    status = 200
    routes = read_door.Routes({"read_page": "read_memory", "search_memory": "ask_memory"})
    door = read_door_ingress.DoorUpstream(tmp_path / "door.sock")
    in_shadow = {"command": "find_related", "reason": "titles", "switch": "shadow", "count": 1, "timed": 1,
                 "mean_worker_ms": 9000.0}

    async def scenario() -> None:
        nonlocal status
        await door._client.aclose()
        door._client = httpx.AsyncClient(transport=httpx.MockTransport(ended), base_url="http://localhost")
        async with httpx.AsyncClient(transport=httpx.MockTransport(worked), base_url="http://worker") as worker:
            ingress = ServiceIngress()
            ingress.door = door
            ingress.resume(worker)

            async def ask(*of: str, count: int = 1) -> None:
                for _ in range(count):
                    await _call(ingress, scope=_scope(target="/mcp"), body=tool_call(*of))

            door.advertise(routes, None, "1.0.0")
            await ask("read_page", "titles", count=3)
            door.advertise(routes, None, "1.1.0")
            await ask("read_page", "args_unported", count=5)
            await ask("search_memory", "args_unported", count=2)
            await ask("read_page")  # the door served it
            await ask("read_page", "not_owner")
            await ask("read_page", "args_unported", recall_canary.CANARY_CLIENT_NAME)
            status = 401
            await ask("read_page", "args_unported")
            # The next probe of the same release, and one of a door that is not ready.
            door.advertise(routes, None, "1.1.0")
            door.advertise(None)
        await door._client.aclose()

    asyncio.run(scenario())
    assert len(asked) == 13
    manager = SimpleNamespace(
        read_door=SimpleNamespace(status=lambda: {"summary": "", "door": {"pid": 1, "handed_back": [in_shadow]}}),
        ingress=SimpleNamespace(door=door))
    found = read_door_supervisor.status(manager)
    assert found["door"] == {"pid": 1}
    assert [(line["command"], line["reason"], line["switch"], line["count"], line["timed"]) for line in found["handed_back"]
            ] == [("find_related", "titles", "shadow", 1, 1), ("ask_memory", "args_unported", "on", 2, 2),
                  ("read_memory", "args_unported", "on", 5, 5)]
    assert found["handed_back"][1]["mean_worker_ms"] >= 150


def reads(verdict: str, count: int, *classes: str, requests: int | None = None) -> list[Read]:
    """``count`` reads of that many different requests, or of only ``requests``."""
    return [Read("read_memory", compared=Compared(verdict, classes), input=str(n % (requests or count))) for n in range(count)]


@pytest.mark.parametrize(("kept", "forbids"), [
    (reads("differs", 10, "truth", "$.reply.body:value"),
     ["truth", "$.reply.body:value", "equal replies: 0 of 10, below 99.9%",
      "not known yet: 10 of the 1000 comparisons that firm evidence has",
      "not known yet: 10 of the 100 different requests that firm evidence has"]),
    (reads("same", 999) + reads("differs", 1, "$.reply.mtime:value"), ["$.reply.mtime:value"]),
    (reads("same", 998) + reads("differs", 2, "$.reply.mtime:value"),
     ["$.reply.mtime:value", "equal replies: 998 of 1000, below 99.9%"]),
    (reads("same", 999) + reads("python_cold_titles", 5, "$.reply.body:value") + reads("worker_failed", 5),
     ["not known yet: 999 of the 1000 comparisons that firm evidence has"]),
    (reads("same", 1000), []),
    (reads("same", 1000) + reads("differs", 1, "notice"), ["notice"]),
    (reads("same", 1080) + reads("store_moved", 60) + reads("titles_unverified", 60, "$.reply.body:value"), []),
    (reads("same", 1080) + reads("store_moved", 60) + reads("titles_unverified", 61, "$.reply.body:value"),
     ["too_many_not_compared: 121 of the 1201 answers of the engine (titles_unverified 61, store_moved 60)"]),
    (reads("same", 1000) + reads("python_cold_titles", 500, "$.reply.body:value"), []),
    (reads("same", 1000) + [Read("read_memory", reason="args_unported", input=str(n)) for n in range(5000)], []),
    (reads("same", 1000, requests=1), ["not known yet: 1 of the 100 different requests that firm evidence has"]),
    (reads("same", 1000, requests=99), ["not known yet: 99 of the 100 different requests that firm evidence has"]),
    (reads("same", 1000, requests=100), []),
    ([], ["not known yet: 0 of the 1000 comparisons that firm evidence has",
          "not known yet: 0 of the 100 different requests that firm evidence has"]),
], ids=["wrong replies", "one class that nobody explained", "too few equal", "too few to say", "nothing",
        "a notice", "one answer in ten unchecked", "one more", "titles that Python's own table proved", "many reads that Python answered", "one request", "99 requests",
        "100 requests", "no read"])
def test_every_reason_that_forbids_a_switch_is_named(shadow, kept, forbids):
    """Catches a status that shows wrong replies and says that nothing blocks."""
    shadow.keep(kept, [] if kept else [Tally("read_memory", "not_owner")])
    found = shadow.summary()["read_memory"]
    assert found["blocks_a_switch"] == found["this_release"]["blocks_a_switch"] == forbids
    assert found["summary"].endswith("; nothing here forbids a switch") is (not forbids)
    assert f"{found['not_wholly_compared']['count']} of {found['answers']} answers were not wholly" in found["summary"]


@pytest.mark.parametrize(("kept", "forbids"), [
    (reads("same", 1000), []),
    (reads("same", 1000) + reads("differs", 1, "truth"), ["truth"]),
    ([], ["not known yet: 0 of the 1000 comparisons that firm evidence has",
          "not known yet: 0 of the 100 different requests that firm evidence has"]),
], ids=["nothing", "a wrong reply", "no read"])
def test_a_command_that_is_on_against_its_shadow_is_named_once_in_the_log_and_in_the_status(
    vault, monkeypatch, caplog, kept, forbids
):
    """Catches a switch that somebody set too early, or left on over an upgrade, and that nothing ever mentions."""
    with closing(Shadow(vault)) as earlier:
        earlier.keep(kept, [])
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setattr(read_door_serve, "prime", lambda: None)
    monkeypatch.setattr(read_door_serve, "routes", lambda _held_over: read_door.Routes({"read_page": "read_memory"}))
    door = Door()
    with caplog.at_level(logging.WARNING, logger="evermatter.read_door_process"):
        door.warm()

    assert door.routes is not None and door.shadowed is None, "the warning stops nothing, and no shadow runs"
    assert door.status()["on_unproven"] == ({"read_memory": forbids} if forbids else {})
    warned = [record.getMessage() for record in caplog.records if "read_door_on_unproven" in record.getMessage()]
    assert len(warned) == bool(forbids) and all(reason in warned[0] for reason in forbids)
    manager = SimpleNamespace(
        read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": door.status()}),
        ingress=SimpleNamespace(door=SimpleNamespace(status=dict, handed_back=list)))
    said = (f"; read_memory is on, and its comparisons in this release name against that: {'; '.join(forbids)}. This is a warning:"
            " the door serves the command without that evidence" if forbids else "")
    assert read_door_supervisor.status(manager)["summary"] == f"door healthy{said}"

    # The replies that it serves are compared too, so a fault that shows later is named without a restart.
    door.shadow.keep([Read("read_memory", reason=read_door_shadow.SAMPLED, compared=Compared("differs", ("governance",)))], [])
    assert door.status()["on_unproven"]["read_memory"][0] == "governance"
    door.shadow.close()


def _refused(tmp_path) -> None:
    with closing(start_embedded(tmp_path / "leases.sqlite", bearer_token="right", operator_token=None)) as coordinator:
        LeaseCoordinatorClient(LeaseConfig(url=coordinator.url, vault_id="main", replica_id="r", token="wrong")).status()


def _away(tmp_path) -> None:
    LeaseCoordinatorClient(LeaseConfig(url="http://127.0.0.1:9", vault_id="main", replica_id="r", token="right")).status()


def _broken(tmp_path) -> None:
    raise OSError("a fault with no name of its own")


@pytest.mark.parametrize(("ask", "named"), [
    (_refused, "coordinator_refused"), (_away, "coordinator_unavailable"), (_broken, "error"),
], ids=["a wrong credential", "no coordinator", "any other fault"])
def test_a_door_that_cannot_warm_names_the_fault_in_the_status_and_once_in_the_log(
    vault, tmp_path, monkeypatch, caplog, ask, named
):
    """Catches a door that waits for ever without a name, and a log that fills with one traceback for each new try."""
    tries, seen = iter(range(3)), []

    def prime() -> str:
        seen.append(door.status()["waiting"])
        for _again in tries:
            ask(tmp_path)
        return "warmed"

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setattr(read_door_process, "WAIT_SECONDS", 0)
    monkeypatch.setattr(read_door_serve, "prime", prime)
    monkeypatch.setattr(read_door_serve, "routes", lambda _held_over: read_door.Routes({}))
    door = Door()
    with caplog.at_level(logging.WARNING, logger="evermatter.read_door_process"):
        door.warm()
    assert seen == ["starting", named, named, named] and door.waiting is None and door.status()["listing"] == "warmed"
    assert [record.getMessage() for record in caplog.records] == [f"the read door did not warm: {named}"]


def test_unknown_marks_take_away_an_equal_reply_and_never_a_difference(shadow):
    """Catches a core with another body in one read of ten, which nothing blocks because the worker's marks are gone."""
    wrong, equal = (settled(compare(mcp(REPLY), its), moved=False, marked=False, again=False) for its in (WRONG, mcp(REPLY)))
    assert equal.verdict == "marks_unknown"
    shadow.keep(reads("same", 1000) + [Read("read_memory", compared=wrong, input=str(n)) for n in range(111)], [])
    assert shadow.summary()["read_memory"]["this_release"]["blocks_a_switch"][0] == "truth"
    assert shadow.summary()["read_memory"]["this_release"]["not_wholly_compared"]["count"] == 111


ROWS = {"rows": [{"id": 1}, {"id": 2}], "total": 2}
NOT_FOUND = "Error calling tool 'read_page': NOT_FOUND: no such page"


@pytest.mark.parametrize(("worker", "door", "kept_back", "named"), [
    (mcp(REPLY), mcp({**REPLY, "body": "Ship on Monday"}), None, "truth"),
    (mcp(REPLY), mcp({"path": PAGE, "status": "active"}), None, "truth"),
    (mcp(REPLY), mcp({**REPLY, "mtime": 1}), None, "$.reply.mtime:extra"),
    (mcp({**REPLY, "mtime": 1}), mcp({**REPLY, "mtime": 2}), None, "$.reply.mtime:value"),
    (mcp(ROWS), mcp({**ROWS, "rows": [{"id": 2}, {"id": 1}]}), None, "truth"),
    (mcp(ROWS), mcp({**ROWS, "rows": [{"id": 1}]}), None, "truth"),
    (mcp(ROWS), mcp({**ROWS, "rows": [{"id": 1}, {"id": 2}, {"id": 3}]}), None, "truth"),
    (mcp(ROWS), mcp({**ROWS, "total": 3}), None, "truth"),
    (mcp(REPLY), mcp({**REPLY, "path": "Knowledge Base/Notes/Hidden.md"}), None, "governance"),
    (mcp(REPLY), mcp(REPLY, text="another text"), None, "truth"),
    (mcp(None, error=NOT_FOUND), mcp(REPLY), None, "governance"),
    (mcp(REPLY), mcp(None, error=NOT_FOUND), None, "truth"),
    (mcp(None, error=NOT_FOUND), mcp(None, error="INVALID_PATH: no such page"), None, "$.refused.NOT_FOUND:value"),
    (mcp({**REPLY, "save_notice": NAMED}), mcp(REPLY), None, "notice"),
    (mcp(REPLY), mcp(REPLY), {"heat:a": "withheld $.links[]"}, "governance"),
], ids=["body", "field-less", "field-more", "field", "order", "row-less", "row-more", "total", "page", "message",
        "only-the-worker-refused", "only-the-door-refused", "refusal", "notice", "kept-back"])
def test_every_kind_of_difference_blocks_when_the_worker_s_marks_are_gone(shadow, worker, door, kept_back, named):
    """Catches unknown marks that excuse any kind of difference: the one wrong read among a thousand then blocks nothing."""
    wrong = settled(compare(worker, door, None, kept_back), moved=False, marked=False, again=True)
    shadow.keep(reads("same", 1000) + [Read("read_memory", compared=wrong, input="x")], [])
    assert shadow.summary()["read_memory"]["this_release"]["blocks_a_switch"][:1] == [named]


def test_only_a_class_that_the_repository_explains_blocks_nothing(shadow, monkeypatch):
    assert all(reply_judge.EXPLAINED.values())
    monkeypatch.setitem(reply_judge.EXPLAINED, "$.reply.mtime:value", "an invented reason")
    monkeypatch.setitem(reply_judge.EXPLAINED, "truth", "no reason explains this one")
    shadow.keep(reads("same", 9999) + reads("differs", 1, "$.reply.mtime:value"), [])
    assert shadow.summary()["read_memory"]["blocks_a_switch"] == []
    shadow.keep(reads("differs", 1, "truth", "$.reply.mtime:value"), [])
    assert shadow.summary()["read_memory"]["blocks_a_switch"] == ["truth"]


def test_the_rows_have_a_limit_and_the_counts_and_reasons_have_none(vault, monkeypatch):
    """Catches a store that grows without end, equal reads that push out the evidence against a switch, and a limit that
    changes a share or loses a reason."""
    kept = [*reads("differs", 1, "governance", "$.reply.path:extra"), *reads("same", 6),
            *reads("differs", 4, "truth", "$.reply.body:value"),
            *[Read("read_memory", reason="args_unported", input="a")] * 2,
            Read("read_memory", reason="scrubbed", compared=Compared("only_the_door_kept_back", ("governance", "filtered $.body")))]
    counts = {}
    # A request goes with its row, so the number of different ones is of the rows that are kept.
    monkeypatch.setattr(read_door_shadow, "ENOUGH_REQUESTS", 0)
    for limits in ((100, 100), (3, 2)):
        monkeypatch.setattr(read_door_shadow, "KEPT_ROWS", limits[0])
        monkeypatch.setattr(read_door_shadow, "KEPT_BLOCKING", limits[1])
        monkeypatch.setattr(read_door_shadow, "SIDECAR_NAME", f"shadow-{limits[0]}.sqlite")
        with closing(Shadow(vault)) as store:
            for read in kept:
                store.keep([read], [])
            found = store.summary()["read_memory"]
            rows = store._connection.execute("SELECT blocks, COUNT(*) FROM reads GROUP BY blocks").fetchall()
        assert dict(rows) == ({0: 8, 1: 6} if limits[0] == 100 else {0: 3, 1: 2})
        counts[limits] = {name: value for name, value in found.items()
                          if name not in ("since", "distinct_inputs", "ms", "this_release", "canary")}
    assert counts[100, 100] == counts[3, 2]
    assert counts[3, 2]["blocks_a_switch"][:4] == ["governance", "truth", "$.reply.body:value", "$.reply.path:extra"]
    assert counts[3, 2]["classes"]["differs"]["governance"] == 1 and counts[3, 2]["reads"] == 14


def test_a_sample_of_the_served_replies_counts_for_a_switch_and_in_no_share_of_the_answered_reads(vault, monkeypatch):
    """Catches a served reply that makes the engine look as if it answered more reads than it did, one that is listed as
    handed back, and a sample whose fault forbids nothing."""
    served = lambda verdict, *classes: Read(  # noqa: E731
        "read_memory", reason=read_door_shadow.SAMPLED, compared=Compared(verdict, classes), input=verdict, worker_ms=5)
    kept = [Read("read_memory", compared=Compared("same"), input="a"), Read("read_memory", reason="deadline"),
            *[served("same")] * 3, served("differs", "truth", "$.reply.body:value"), served("store_moved")]
    for name, limit in (("rows", 100), ("counts", 1)):
        monkeypatch.setattr(read_door_shadow, "KEPT_ROWS", limit)
        monkeypatch.setattr(read_door_shadow, "SIDECAR_NAME", f"{name}.sqlite")
        with closing(Shadow(vault)) as store:
            for read in kept:
                store.keep([read], [])
            found, handed_back = store.summary()["read_memory"]["this_release"], store.handed_back()
        assert (found["reads"], found["answered"]["count"], found["sampled"]) == (2, 1, 5)
        assert found["handed_back"] == {"deadline": {"count": 1, "share": 0.5}}
        assert [line["reason"] for line in handed_back] == ["deadline"]
        assert (found["same"]["count"], found["compared"], found["not_compared"]) == (4, 5, {"store_moved": 1})
        assert found["blocks_a_switch"][:2] == ["truth", "$.reply.body:value"]
        assert found["answers"] == 6 and found["not_wholly_compared"] == {"count": 1, "share": 1 / 6}
        assert found["blocks_a_switch"][-1] == "too_many_not_compared: 1 of the 6 answers of the engine (store_moved 1)"
        assert found["summary"].startswith(
            "the engine would have answered 1 of 2 reads by the owner; the door selected 5 served reads for comparison; "
            "4 of 5 full comparisons are equal; 1 of 6 answers were not wholly compared (store_moved 1)")


def test_a_commit_since_the_worker_was_asked_counts_as_one_between_the_two_reads():
    """Catches a commit that the worker read before and the door after, which the door's own look at the store misses."""
    worker = WorkerReply(200, True, 10, 50, time.monotonic(), [], b"")
    now = time.time()
    store = lambda at, size=1: (("collections.sqlite", int(at * 1e9), size),)  # noqa: E731
    assert not moved(store(now - 60), store(now - 60), worker)
    assert moved(store(now - 60), store(now - 60, 2), worker) and moved(store(now - 60), store(now - 60, 2), None)
    assert moved(store(now - 0.04), store(now - 0.04), worker), "50 ms ago the worker got the request"


# -- the two halves together ------------------------------------------------------------------------------------


class Halves:
    """An ingress half whose door is a ``Gate`` in this process, around a stand-in for the served flow."""

    def __init__(self, vault, shadow):
        self.vault, self.shadow, self.asked, self.owners = vault, shadow, [], True
        self.answer = lambda attempt: mcp(REPLY)
        #: What the worker answers when it is asked once more, and with which header it was.
        self.again, self.repeats = (200, mcp(REPLY)), []
        #: What happens while it answers that.
        self.meanwhile = lambda: asyncio.sleep(0)
        self.gate = Gate(self._app)
        self.upstream = read_door_ingress.DoorUpstream(vault / "no.sock")
        self.upstream._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=lambda *call: self.gate(*call)), base_url="http://localhost", timeout=None)
        self.upstream.advertise(None, DOOR.shadowed)

    async def _app(self, scope, receive, send):
        attempt = read_door.ATTEMPT.get()
        assert attempt.shadow
        attempt.owners = self.owners
        self.asked.append(json.loads((await receive())["body"]))
        body = self.answer(attempt)
        if asyncio.iscoroutine(body):
            body = await body
        attempt.served = body is not None
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body or b""})

    async def read(self, reply=None, status=200, path="/mcp", tool="read_page", client="a-client", arguments=None):
        """One request as the ingress handles it: why the door got no copy of it, or None."""
        arguments = arguments or {"page": PAGE}
        body = json.dumps(arguments if path != "/mcp" else {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": tool, "arguments": arguments,
                "_meta": {"io.modelcontextprotocol/clientInfo": {"name": client, "version": "1"}}}}).encode()
        scope = {"type": "http", "method": "POST", "path": path, "headers": []}
        assert self.upstream.may_want(scope) and not self.upstream.wants(scope, body)

        async def ask_worker(again):
            self.repeats.append(again.headers)
            await self.meanwhile()
            again.status, again.whole = self.again[0], self.again[0] == 200
            again.part(self.again[1])

        copy = self.upstream.copy(scope, path.encode(), [(b"content-length", str(len(body)).encode())], body, ask_worker)
        assert bool(copy.headers) is (copy.unseen is None), "the worker marks only what the door asks about"
        copy.status, copy.whole = status, status is not None
        copy.part(mcp(REPLY) if reply is None else reply)
        copy.end()
        await asyncio.gather(*self.upstream._copies)
        return copy.unseen

    def counted(self, command="read_memory"):
        return self.shadow.summary().get(command)


@pytest.fixture
def halves(vault, shadow, monkeypatch):
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "shadow")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)
    monkeypatch.setattr(DOOR, "shadow", shadow)
    monkeypatch.setattr(DOOR, "link", SimpleNamespace(marks=lambda copy: [], dropped=0))
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes(
        {"read_page": "read_memory"}, {"/api/read_memory": "read_memory"}))
    # The vault is as new as the test. By the time of its manifest that would be a change beside the first read.
    os.utime(connector_boundary._manifest_location(vault), (0, 0))
    return Halves(vault, shadow)


def test_a_difference_is_kept_with_its_class_and_never_with_its_text(halves, vault):
    async def scenario():
        await halves.read()
        halves.answer = lambda attempt: mcp({**REPLY, "body": "Ship on Monday", "status": "draft"})
        await halves.read()
        await halves.read(path="/api/read_memory")

    asyncio.run(scenario())
    found = halves.counted()
    assert found["same"]["count"] == 1 and found["blocks_a_switch"][:3] == ["truth", "$.reply.body:value", "$.reply.status:value"]
    assert found["not_compared"] == {}
    assert found["handed_back"] == {"surface": {"count": 1, "share": 0.3333}}, "a REST read counts, and does not run"
    assert len(halves.asked) == 2
    kept = state_paths.vault_state_dir(vault) / read_door_shadow.SIDECAR_NAME
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    rows = halves.shadow._connection.execute("SELECT * FROM reads WHERE verdict = 'differs'").fetchall()
    assert len(rows) == 1 and PAGE in str(rows), "the row holds the request, so that the read can be repeated"
    assert "Friday" not in str(rows) and "Monday" not in str(rows)


def test_a_kept_request_holds_nothing_that_was_said_and_no_key(halves, vault):
    """Catches a private file from which somebody reads a conversation or a session's key, or confirms a guess at one."""
    said = {"focus": "The heron left the harbour at dusk", "recent": ["Who fed the heron?"]}
    turn, person, speaker = "Kus on hõbehaigur?", "Ada Invented", "Bo Invented"
    key, token = "as1.invented-key-of-a-session", "gho_" + "4kT9" * 9
    arguments = {"turn": turn, "conversation": said, "authorization_session_credential": key, "purpose": f"Bearer {token}",
                 "options": {"people": [person], "speakers": [speaker]},
                 "filters": {"$and": [{"page.speakers": {"$contains": speaker}}, {"page.frontmatter:/Speakers": speaker}]},
                 "where": [{"column": "speakers", "op": "eq", "value": speaker}, {"field": "people", "op": "in", "values": [person]}],
                 "sent_as_text": json.dumps({"page.speakers": {"$contains": speaker}}),
                 "workspace": {"path": "/harbour"}}
    halves.answer = lambda attempt: mcp({**REPLY, "status": "draft"})
    asyncio.run(halves.read(arguments=arguments))
    (kept,), = halves.shadow._connection.execute("SELECT request FROM reads WHERE verdict = 'differs'").fetchall()
    assert "/harbour" in kept, "control: the row holds the request"
    lengths = json.loads(kept)[1]
    assert lengths["turn"] == {"bytes": len(turn.encode()) + 2} and lengths["conversation"] == {"bytes": len(json.dumps(said))}
    texts = [turn, person, speaker, key, token, *said["recent"], said["focus"]]
    whole = [json.dumps(one, sort_keys=True, ensure_ascii=False) for one in (said, turn, ["read_memory", arguments], [
        "read_memory", {name: one for name, one in arguments.items() if name != "authorization_session_credential"}])]
    digests = [hashlib.sha256(text.encode()).hexdigest()[:16] for text in (*texts, *whole)]
    files = [file for file in state_paths.vault_state_dir(vault).rglob("*") if file.is_file()]
    assert halves.shadow.path in files
    found = {text for file in files for text in (*texts, *digests) if text.encode() in file.read_bytes()}
    assert not found


def test_a_warm_worker_can_verify_the_original_packet(halves):
    worker = mcp({**REPLY, "cited_by": {"state": "warming"}})
    original = mcp({**REPLY, "cited_by": {"state": "ready", "count": 0}})
    halves.answer = lambda _attempt: original
    halves.again = (200, original)
    asyncio.run(halves.read(worker))
    found = halves.counted()
    assert len(halves.asked) == 1
    assert found["answers"] == found["compared"] == found["same"]["count"] == 1


def test_a_store_of_an_earlier_release_forgets_its_requests(vault, monkeypatch):
    """Catches a request that an earlier release kept as it came, and that stays in the file or in the log beside it, also
    when that release ran again after a rollback; and an upgrade that loses the requests of a release with the rule."""
    said, gone, digest = "The heron left the harbour at dusk", "The seal came back at dawn", "0123456789abcdef"
    row, deleted = (Read("read_memory", compared=Compared("differs", ("truth",)), input=digest,
                         request=f'["read_memory", {{"turn": "{text}"}}]') for text in (said, gone))

    def held(store) -> set[str]:
        files = [file.read_bytes() for file in store.path.parent.glob(f"{store.path.name}*")]
        return {text for text in (said, gone, digest) for file in files if text.encode() in file}

    with closing(Shadow(vault)) as store:
        store.keep([deleted] * 200 + [row] * 200, [])
        # The earlier release had no rule, and deleted rows without wiping them.
        store._connection.executescript("PRAGMA secure_delete = OFF; DELETE FROM reads WHERE id <= 200;"
                                        "ALTER TABLE reads DROP COLUMN cut; PRAGMA user_version = 0;"
                                        "PRAGMA wal_checkpoint(TRUNCATE)")
        assert held(store) == {said, gone, digest}, "control"
    with closing(Shadow(vault)) as store:
        rows = store._connection.execute("SELECT verdict, request, input FROM reads").fetchall()
        assert rows == [("differs", None, None)] * 200, "the counts stay"
        assert not held(store)
        store.keep([row], [])
    monkeypatch.setattr(read_door_shadow, "__version__", "9.9.9")
    with closing(Shadow(vault)) as store:
        assert store._connection.execute("SELECT count(request) FROM reads").fetchall() == [(1,)], "an upgrade keeps them"
        with store._connection:
            store._connection.execute("INSERT INTO reads (at, release, command, canary, moved, blocks, request, input)"
                                      " VALUES (1, '0.0.1', 'read_memory', 0, 0, 1, ?, ?)", (gone, gone))
        assert gone in held(store), "control: the earlier release ran again"
    with closing(Shadow(vault)) as store:
        kept = store._connection.execute("SELECT release, count(request) FROM reads GROUP BY release ORDER BY release").fetchall()
        assert kept[0] == ("0.0.1", 0) and sum(count for _, count in kept) == 1 and gone not in held(store)


@pytest.mark.parametrize("ended", ["before the new column", "after it"])
def test_a_store_of_an_earlier_release_forgets_a_request_whose_row_is_gone(vault, ended):
    """Catches a store without a row that still holds the text of the rows that an earlier release deleted, also when an
    earlier start ended between the new column, which stands at once, and the file that is written anew."""
    gone = "The seal came back at dawn"
    with closing(Shadow(vault)) as store:
        store.keep([Read("read_memory", compared=Compared("differs", ("truth",)), request=gone)] * 200, [])
        column = "" if ended == "after it" else "ALTER TABLE reads DROP COLUMN cut;"
        store._connection.executescript(f"PRAGMA secure_delete = OFF; DELETE FROM reads; {column} PRAGMA user_version = 0;"
                                        "PRAGMA wal_checkpoint(TRUNCATE)")
        assert gone.encode() in store.path.read_bytes(), "control"
    with closing(Shadow(vault)) as store:
        assert not [file for file in store.path.parent.glob(f"{store.path.name}*") if gone.encode() in file.read_bytes()]


def test_a_store_that_a_start_has_done_is_not_written_anew_by_the_next(vault):
    """Catches a mark that is never set, after which each start writes the whole file once more."""
    row = Read("read_memory", compared=Compared("differs", ("truth",)), request="The heron left the harbour")
    with closing(Shadow(vault)) as store:
        store.keep([row], [])
    said = []
    with closing(Shadow(vault)) as store:
        store._connection.set_trace_callback(said.append)
        store._forget_old_requests()
        store._connection.set_trace_callback(None)
        assert said and not [one for one in said if one.startswith(("UPDATE", "VACUUM", "ALTER"))], said
        assert store._connection.execute("SELECT count(request) FROM reads").fetchall() == [(1,)]


def test_a_name_that_is_cut_belongs_to_a_numbered_rule():
    """Catches a name that is added, here or in the call ledger, while the rows of the rule before keep what it cuts. Give
    ``_RULE`` the next number with the new name."""
    assert (read_door_shadow._RULE, read_door_shadow._ONLY_LENGTH) == (1, {"conversation", "people", "speakers", "turn"})


@pytest.mark.parametrize(("setting", "digest"), [("EVERMATTER_DISABLE_QUERY_LOG", True), ("EVERMATTER_CLOUD_CELL", False)])
def test_a_service_that_logs_no_queries_keeps_no_request(halves, monkeypatch, setting, digest):
    """Catches a second place that keeps what the owner's setting keeps out of the query log, and a digest of it on a
    service that logs no private content."""
    monkeypatch.setenv(setting, "1")
    halves.answer = lambda attempt: mcp({**REPLY, "status": "draft"})
    asyncio.run(halves.read())
    (request, counted), = halves.shadow._connection.execute("SELECT request, input FROM reads").fetchall()
    assert request is None and (counted is not None) is digest


def test_a_release_that_the_worker_refused_blocks_the_switch(halves):
    asyncio.run(halves.read(reply=b"", status=401))
    assert halves.counted()["blocks_a_switch"][:2] == ["governance", "$.status.401:value"]


def moves(monkeypatch, *changes: bool) -> None:
    """Let the store change during each of the door's next reads, or not."""
    seen = iter([(("store", 0, size),) for number, change in enumerate(changes) for size in (2 * number, 2 * number + change)])
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: next(seen))


RULE = "Knowledge Base/_Governance/rules/unrelated-owner.yaml"


@pytest.mark.parametrize("change", ["the level", "a setting of the machine", "a rule", "a rule less", "the access file"])
def test_a_changed_setting_or_rule_of_access_is_a_change_between_two_reads(vault, change):
    """Catches a right engine whose reply is held against a level or an access rule of after it, and so counts as wrong."""
    for folder in ("scopes", "rules"):
        ((vault / RULE).parents[1] / folder).mkdir(parents=True, exist_ok=True)
    _deny_unrelated_folder_to_owner(vault)
    if change == "a rule":
        (vault / RULE).unlink()
    for path in (vault / RULE).parents[1].rglob("*"):  # of long ago, so only the change itself is new
        os.utime(path, (1, 1))
    before = read_door_shadow.moment(vault)
    assert read_door_shadow.moment(vault) == before and not moved(before, before, None), "control: nothing changed"
    began = time.monotonic()
    if change == "the level":
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            memory_settings.op_memory_settings(vault, change={"involvement": "light"})
    elif change == "a setting of the machine":
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            memory_settings.op_memory_settings(vault, change={"link_suggestions": "off"})
    elif change == "a rule":
        _deny_unrelated_folder_to_owner(vault)
    elif change == "a rule less":
        (vault / RULE).unlink()
    else:
        access.access_config_path(vault).write_text('excluded: ["Notes/Unrelated"]\n', encoding="utf-8")
    after, ended = read_door_shadow.moment(vault), time.monotonic()
    assert moved(before, after, None)
    worker = WorkerReply(200, True, 0, (ended - began) * 1000, ended, [], b"")
    assert moved(after, after, worker), "the worker began before the change, and the door after it"


WRONG = mcp({**REPLY, "body": "Ship on Monday"})
A_PAGE_TOO_MANY = mcp({**REPLY, "path": "Knowledge Base/Notes/Hidden.md"})


@pytest.mark.parametrize(("changes", "door", "again", "counts", "asked"), [
    ((True, False), [WRONG, mcp(REPLY)], (200, mcp(REPLY)), {"store_moved": 1}, 2),
    ((True, True), [WRONG, mcp(REPLY)], (200, mcp(REPLY)), {"store_moved": 1}, 2),
    ((True, False), [WRONG, WRONG], (200, mcp(REPLY)), {"differs": 1}, 2),
    ((True, True), [WRONG, WRONG], (200, mcp(REPLY)), {"store_moved": 1}, 2),
    ((True, False), [WRONG, WRONG], (500, b""), {"store_moved": 1}, 2),
    ((True, False), [WRONG, None], (200, mcp(REPLY)), {"store_moved": 1}, 2),
    ((True, False), [A_PAGE_TOO_MANY, A_PAGE_TOO_MANY], (200, mcp(REPLY)), {"differs": 1}, 2),
    ((True, False), [A_PAGE_TOO_MANY, mcp(REPLY)], (200, mcp(REPLY)), {"store_moved": 1}, 2),
    ((True, False), [A_PAGE_TOO_MANY, None], (200, mcp(REPLY)), {"store_moved": 1}, 2),
    ((False,), [A_PAGE_TOO_MANY], None, {"differs": 1}, 1),
    ((True, True), [WRONG, A_PAGE_TOO_MANY], (200, mcp(REPLY)), {"differs": 1}, 2),
    ((False,), [WRONG], None, {"differs": 1}, 1),
], ids=["equal", "equal and moved", "a difference", "moved again", "no worker", "no door", "governance twice",
        "a page closed or saved in between", "a page closed in between, and no door since", "governance and nothing moved",
        "governance on the repeat", "nothing moved"])
def test_two_replies_that_differ_beside_a_commit_are_read_once_more(halves, monkeypatch, changes, door, again, counts, asked):
    """Catches a fault that every commit excuses, a commit that counts as a fault, a read that counts twice, and a page
    that the caller may not see and that the store's change explains away, a page that somebody closed or saved between the
    two reads and that forbids a switch, and a second read of a page with a word that a
    worker of the last release does not know: it would keep nothing of that read."""
    moves(monkeypatch, *changes)
    halves.answer, halves.again = lambda attempt: door[len(halves.asked) - 1], again
    asyncio.run(halves.read())
    found = halves.counted()
    assert found["reads"] == 1 and len(halves.asked) == asked
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert ("governance" in found["blocks_a_switch"]) is (door[-1] == A_PAGE_TOO_MANY)
    assert found["undecided"] == (door[0] == A_PAGE_TOO_MANY and door[-1] != A_PAGE_TOO_MANY)
    if changes[0] and "differs" not in counts:
        assert found["compared"] == found["distinct_inputs"] == 0
        assert found["not_wholly_compared"]["count"] == 1
    ((_, marked),) = halves.repeats[0] if halves.repeats else ((None, b" again"),)
    assert marked.endswith(b" again") and len(halves.repeats) == asked - 1
    assert halves.upstream.status()["shadow"]["not_yet_counted"] == []


#: A recall with the map of before a save and with the one of after it, and one from which a live page is gone.
EARLIER, LATER, DROPPED = (mcp({**RECALL, "map": {"stale": stale, "items": [{"ref": ref} for ref in refs]}})
                           for stale, refs in ((True, [MOORINGS]), (False, [MOORINGS, FOG]), (False, [FOG])))


@pytest.fixture
def recalled(halves, monkeypatch):
    """The two halves with a door that shadows recalls. It answers what ``halves.answer`` says and let every page of it go."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "shadow")
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({"recall_context": "activate_context"}))
    monkeypatch.setattr(DOOR, "_held", type(DOOR._held)())
    halves.upstream.advertise(None, DOOR.shadowed)

    def answers(*door):
        def answer(attempt):
            attempt.command, attempt.lets_go = read_door.RECALL, {MOORINGS, FOG}.__contains__
            return door[min(len(halves.asked), len(door)) - 1]

        halves.answer = answer

    halves.answers = answers
    return halves


def test_the_shadow_compiles_vocabulary_from_before_the_worker_delivered_it(recalled, monkeypatch):
    prior = "previous@"
    token = read_door._LEFT.set([])
    try:
        read_door.vocabulary_mark(prior)
        read_door.left_to_record(read_door.VOCABULARY_WON)
        marks = list(read_door._LEFT.get())
    finally:
        read_door._LEFT.reset(token)
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks)
    presented = mcp({**RECALL, "vocabulary_delta": WORDS})

    def engine(attempt):
        assert attempt.vocabulary == (prior, True)
        attempt.command = read_door.RECALL
        return presented

    recalled.answer = engine
    asyncio.run(recalled.read(presented, tool="recall_context", arguments={"turn": "Find agate."}))
    status = recalled.counted("activate_context")
    assert status["same"]["count"] == 1 and status["not_wholly_compared"]["count"] == 0


OTHER_WORDS = {"new": 1, "entries": [{"registry": "relations", "key": "vault.fens", "label": "Fens"}]}


@pytest.mark.parametrize(("engine", "again", "still_unread", "counts"), [
    (WORDS, WORDS, False, {"same": 1}), (OTHER_WORDS, WORDS, False, {"differs": 1}), (None, WORDS, False, {"differs": 1}),
    (WORDS, None, True, {"worker_warming": 1}),
], ids=["right", "other words", "no words", "unread again"])
def test_the_second_read_answers_for_the_vocabulary_that_the_first_one_did_not_get_to(
        recalled, monkeypatch, engine, again, still_unread, counts):
    """Catches a right engine that a busy worker turns into a wrong one, because its second read got no sample to answer from,
    and an engine with wrong words that the first read's silence excuses for good."""
    def said(words):
        return mcp({**RECALL, **({"vocabulary_delta": words} if words else {})})

    def left(words):
        return [{"kind": "claim", "scope": "vocabulary_delta", "value": "new"},
                {"kind": "vocabulary_proposal", "block": words}] if words else []

    unread = read_door.mark({"kind": read_door.VOCABULARY_UNREAD})
    marks = [[unread], [unread] if still_unread else [*map(read_door.mark, left(again))]]
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks.pop(0))

    def answer(attempt):
        assert attempt.vocabulary is None, "the worker had no sample to hand on"
        attempt.command, attempt.vocabulary = read_door.RECALL, ("told@", True)
        attempt.intents += left(engine)
        return said(engine)

    recalled.answer, recalled.again = answer, (200, said(again))
    asyncio.run(recalled.read(said(None), tool="recall_context", arguments={"turn": "Find agate."}))
    found = recalled.counted("activate_context")
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    (sent,) = recalled.repeats
    assert json.loads(dict(sent)[read_door.VOCABULARY_HEADER]) == ["told@", True]


def led(why, *more, **others):
    """The recall of one lead with the words of its link, and of ``more`` leads."""
    first = {"ref": MOORINGS, "links": [{"target_ref": FOG, "why": why}]}
    return {**RECALL, "task_context": {"candidates": [first, *more]}, **others}


def summarised(**parts):
    """A recall as its caller gets it, with the summary and the limits that its parts give it, and the marks that this leaves.
    It has no receipt, because the judge looks for that in the store."""
    packet, marks = summary_packet(**parts), []
    del packet["served_context_id"]
    token = read_door._LEFT.set(marks)
    try:
        recall_summary.attach(packet)
    finally:
        read_door._LEFT.reset(token)
    return mcp(recall_summary.project(packet)), marks


#: Two recalls of one turn: with all three leads, and with one less because a part of the search was cut.
ONE_MORE = {"turn_slice": {"state": "ready", "items": [{"ref": FOG, "title": "Rosters", "match": "semantic"}]}}
ONE_LESS = {"turn_slice": {"state": "empty", "items": []}}
CUTS = {"no time": {"request_budget": {"applied": True, "skipped": ["working_set.relevant_due"]}},
        "a lane that failed": {"missing": [{"role": "turn_slice", "reason": "lane_failed"}]},
        "an encoder that was busy": {"turn_slice": {**ONE_LESS["turn_slice"], "semantic_evidence": "busy"}}}


@pytest.mark.parametrize("cut", CUTS)
@pytest.mark.parametrize(("engine", "still_cut", "counts"), [
    (ONE_MORE, False, {"same": 1}), (ONE_LESS, False, {"differs": 1}), (ONE_MORE, True, {"worker_cut": 1}),
], ids=["right", "a lead too few", "cut again"])
def test_a_whole_recall_judges_the_reply_that_a_cut_one_could_not(recalled, monkeypatch, cut, engine, still_cut, counts):
    """Catches a right engine that counts as wrong because it found one lead more than a worker that ran out of time, and
    says so in its summary. And a wrong engine that the cut excuses for good."""
    worker, again = summarised(**{**ONE_LESS, **CUTS[cut]}), summarised(**ONE_MORE)
    assert worker[1] == [read_door.mark({"kind": read_door.CUT_SEARCH})] and again[1] == []
    assert b"found 2 leads" in worker[0] and b"found 3 leads" in again[0]
    marks = [worker[1], worker[1] if still_cut else again[1]]
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks.pop(0))
    recalled.answers(summarised(**engine)[0])
    recalled.again = 200, (worker if still_cut else again)[0]
    asyncio.run(recalled.read(worker[0], tool="recall_context"))
    found = recalled.counted("activate_context")
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert found["not_wholly_compared"]["count"] == ("same" not in counts)
    assert found["undecided"] == ("worker_cut" in counts), "a lead that only the engine names, and that nobody confirmed"
    assert (len(recalled.asked), len(recalled.repeats)) == (1, 1), "the first reply is judged, after one more recall of the worker"


UNQUOTED, QUOTING, MISQUOTING = "linked (out)", "linked (out): Moor it at noon.", "linked (out): Moor it at night."
OTHER_LEAD, NOT_FIT = {"ref": FOG}, {"limits": [recall_summary._LIMIT_DID_NOT_FIT]}


@pytest.mark.parametrize("form", ["short", "full", "rest"])
@pytest.mark.parametrize(("engine", "again", "late", "counts"), [
    (led(QUOTING, **NOT_FIT), led(QUOTING, **NOT_FIT), None, {"same": 1}),
    (led(QUOTING, **NOT_FIT), led(QUOTING, OTHER_LEAD), None, {"differs": 1}),
    (led(MISQUOTING, **NOT_FIT), led(QUOTING, **NOT_FIT), None, {"differs": 1}),
    (led(UNQUOTED, OTHER_LEAD), led(QUOTING, **NOT_FIT), None, {"differs": 1}),
    (led(QUOTING, **NOT_FIT), led(UNQUOTED, OTHER_LEAD), "still cold", {"worker_warming": 1}),
    (led(QUOTING, **NOT_FIT), led(QUOTING, **NOT_FIT), "a commit", {"worker_warming": 1}),
], ids=["right", "a lead too few", "another line", "as the worker without titles", "cold again", "a commit"])
def test_a_worker_with_its_titles_judges_the_recall_that_one_without_them_could_not(
        recalled, monkeypatch, form, engine, again, late, counts):
    """Catches a right engine that counts as wrong because only it could quote a line, which took the room of a lead, a wrong
    one that the worker's missing titles excuse for good, and credit for a reply that nobody judged."""
    path, name = "/mcp", "activate_context"
    if form == "rest":
        path, name = "/api/recall_context", read_door.RECALL_REST
        monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST", "shadow")
        monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({}, {path: name}))
        recalled.upstream.advertise(None, DOOR.shadowed)

    def wire(reply):
        if form == "rest":
            return json.dumps({"success": True, "data": reply}).encode()
        return mcp(recall_summary.project(reply, "full") if form == "full" else reply)

    cold = read_door.mark({"kind": read_door.COLD_TITLES})
    marks = [[cold], [cold] if late == "still cold" else []]
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks.pop(0))
    if late == "a commit":
        moves(monkeypatch, False, False)
    recalled.answers(wire(engine))
    recalled.again = 200, wire(again)
    asyncio.run(recalled.read(wire(led(UNQUOTED, OTHER_LEAD)), tool="recall_context", path=path))
    found = recalled.counted(name)
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert len(recalled.repeats) == 1, "one second read, and no third one"


@pytest.mark.parametrize(("commits", "door", "again", "counts"), [
    ((), [LATER], (200, LATER), {"same": 1}),
    ((), [DROPPED], (200, LATER), {"differs": 1}),
    ((), [LATER], (500, b""), {"worker_behind": 1}),
    ((), [LATER], (401, b""), {"worker_behind": 1}),
    ((False, False), [DROPPED, LATER], (200, LATER), {"first_reply_gone": 1}),
    ((False, False), [LATER, DROPPED], (200, LATER), {"differs": 1}),
    ((False, False), [LATER, None], (200, LATER), {"worker_behind": 1}),
    ((True, False), [DROPPED, LATER], (200, LATER), {"first_reply_gone": 1}),
    ((True, False), [DROPPED, LATER], (500, b""), {"store_moved": 1}),
], ids=["equal", "a first reply that was wrong", "no worker", "the login ended", "equal after a commit", "wrong after a commit",
        "no door after a commit", "equal, and a commit in the first read", "no worker, and a commit in the first read"])
def test_a_recall_beside_an_earlier_map_is_judged_by_the_worker_without_that_map(
        recalled, monkeypatch, commits, door, again, counts):
    """Catches a right engine that a save turns into a wrong one, an engine that caught up and stands in for its own first
    reply, and a first reply that is held against the store of after a commit."""
    marks = [[read_door.mark({"kind": read_door.BEHIND})], []]
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: marks.pop(0))
    if commits:  # each read finds a store of its own, and says here whether that changed during the read as well
        moves(monkeypatch, *commits)
    recalled.answers(*door)
    recalled.again = again
    asyncio.run(recalled.read(reply=EARLIER, tool="recall_context"))
    found = recalled.counted("activate_context")
    assert found["reads"] == 1 and len(recalled.asked) == len(door)
    (((_, asked),),) = recalled.repeats
    assert asked.endswith(b" anew"), "the worker is told to answer without its map"
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert DOOR._held == {}, "no reply stays in this process"


@pytest.mark.parametrize(("notice", "door", "again", "verdict"), [
    ({}, [False, True], 200, "first_reply_gone"), ({}, [False, False], 200, "differs"), ({}, [False, True], 500, "worker_behind"),
    ({"save_notice": ONE_FAILED}, [False, True], 200, "first_reply_gone"),
], ids=["equal", "wrong again", "no worker", "equal, and the first two told of failed saves differently"])
def test_a_first_reply_that_a_new_door_never_had_is_not_judged_by_the_second(recalled, monkeypatch, notice, door, again, verdict):
    """Catches an engine whose old cache a restart of the door cleared, so that nobody ever hears of its wrong reply."""
    def said(refs, *, stale=False, **more):
        return mcp({**RECALL, **more, "map": {"stale": stale, "items": [{"ref": ref} for ref in refs]}})

    marks, right = [[read_door.mark({"kind": read_door.BEHIND})], []], said([MOORINGS, FOG], **notice)
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: marks.pop(0))
    monkeypatch.setattr(DOOR, "hold", lambda copy, served: None)
    recalled.answers(*(right if as_the_worker else said([FOG]) for as_the_worker in door))
    recalled.again = again, right if again == 200 else b""
    asyncio.run(recalled.read(reply=said([MOORINGS], stale=True, **notice), tool="recall_context"))
    rows = recalled.shadow._connection.execute("SELECT verdict, blocks, request IS NOT NULL FROM reads WHERE retry_of IS NULL").fetchall()
    assert rows == [(verdict, verdict == "differs", True)] and len(recalled.repeats) == 1


def test_the_recall_of_a_hook_is_judged_beside_an_earlier_map_as_the_one_over_mcp_is(recalled, monkeypatch):
    """Catches a second read over REST that keeps the earlier map, or that is read as an MCP reply and so never kept."""
    path = "/api/recall_context"
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST", "shadow")
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({}, {path: read_door.RECALL_REST}))
    recalled.upstream.advertise(None, DOOR.shadowed)
    marks = [[read_door.mark({"kind": read_door.BEHIND})], []]
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: marks.pop(0))

    def packet(reply, **said):
        return json.dumps({"success": True, "data": read_door_shadow.Answer.read(reply).result | said}).encode()

    recalled.answers(packet(DROPPED), packet(LATER, save_notice=ONE_FAILED))
    recalled.again = (200, packet(LATER, save_notice=ONE_FAILED))
    asyncio.run(recalled.read(reply=packet(EARLIER, save_notice=ONE_FAILED), path=path))
    found = recalled.counted(read_door.RECALL_REST)
    assert (found["reads"], found["differs"]["count"], found["not_compared"], len(recalled.asked)) == (1, 1, {}, 2)
    (((_, asked),),) = recalled.repeats
    assert asked.endswith(b" anew")


def test_recalls_after_a_save_wait_for_their_turn_and_are_all_compared(recalled, monkeypatch):
    """Catches a worker that builds one map after another for the recalls after a save, a recall that nobody compares
    because it came too soon after the last one, and a wait that lasts on when no door is there to compare it."""
    behind, spans = read_door.mark({"kind": read_door.BEHIND}), []
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: [] if copy.encode() in str(recalled.repeats).encode() else [behind])
    said = {"reply": EARLIER, "tool": "recall_context"}

    async def meanwhile():
        began = time.monotonic()
        await asyncio.sleep(0.02)
        spans.append((began, time.monotonic()))

    def counts():
        found = recalled.counted("activate_context")
        return len(recalled.repeats), found["same"]["count"], found["not_compared"], len(DOOR._held)

    async def scenario():
        await asyncio.gather(*(recalled.read(**said) for _ in range(3)))
        assert counts() == (3, 3, {}, 0) and len(recalled.asked) == 3, "the first replies wait, and no other one is asked"
        for (began, ended), (later, _) in zip(spans, spans[1:], strict=False):
            assert later - ended >= read_door_ingress.MAP_PAUSE * (ended - began), "the worker rests ten times as long"
        waiting = asyncio.create_task(recalled.read(**said))
        await asyncio.sleep(0)
        recalled.upstream.advertise(None)
        await waiting
        assert counts()[:3] == (3, 3, {"worker_behind": 1})

    recalled.answers(LATER)
    recalled.again, recalled.meanwhile = (200, LATER), meanwhile
    asyncio.run(scenario())


def test_what_a_second_read_only_waited_for_makes_no_other_recall_wait(recalled, monkeypatch):
    """Catches recalls after a save that nobody compares, because the worker rests ten times as long as it waited for its
    table of titles, which is no work of it."""
    marks = [[read_door.mark({"kind": read_door.BEHIND})], [f"{read_door.WAITED}60000"]]
    monkeypatch.setattr(DOOR.link, "marks", lambda _copy: marks.pop(0))
    recalled.answers(LATER)
    recalled.again, recalled.meanwhile = (200, LATER), lambda: asyncio.sleep(0.2)
    asyncio.run(recalled.read(EARLIER, tool="recall_context"))
    assert recalled.upstream._next_recall <= time.monotonic()
    assert recalled.counted("activate_context")["same"]["count"] == 1, "the wait is no difference between the two"


def test_a_recall_that_waits_for_its_turn_holds_up_no_other_read(recalled, monkeypatch):
    """Catches a page whose second read stands behind the pause of the recalls."""
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes(
        {"recall_context": "activate_context", "read_page": "read_memory"}))
    recalled.upstream.advertise(None, DOOR.shadowed)
    recalled.answer = lambda attempt: mcp(RECALL if "recall_context" in str(recalled.asked[-1]) else REPLY)

    async def scenario():
        recalled.upstream._next_recall = time.monotonic() + 0.3
        await asyncio.gather(
            recalled.read(reply=mcp({**RECALL, "save_notice": ONE_FAILED}), tool="recall_context"),
            recalled.read(reply=mcp({**REPLY, "save_notice": ONE_FAILED})))

    asyncio.run(scenario())
    assert [header[1].split()[1] for (header,) in recalled.repeats] == [b"again", b"anew"]


def test_the_second_reads_run_one_at_a_time(halves, monkeypatch):
    """Catches a burst of recalls after a save for which the worker builds as many maps at once."""
    commits, running, most = iter(range(1000)), 0, 0
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits)),))

    async def meanwhile():
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.02)
        running -= 1

    async def scenario():
        await asyncio.gather(*(halves.read() for _ in range(3)))

    halves.answer, halves.meanwhile = lambda attempt: WRONG, meanwhile
    asyncio.run(scenario())
    assert len(halves.repeats) == 3 and most == 1


TOLD, GIVEN, UNKNOWN = (mcp({**REPLY, "save_notice": said}) for said in (ONE_FAILED, NAMED, write_intake_notice.UNKNOWN_LINE))
UNTOLD = mcp(REPLY)
NO_ROOM, UNLIKE = mcp(two_saves(form=write_intake_recall.NO_NAMES)), mcp({**two_saves(), "user_summary": "All is saved."})


@pytest.mark.parametrize(("worker", "door", "again", "counts", "asked"), [
    (TOLD, [UNTOLD, TOLD], (200, TOLD), {"notice_differed": 1}, 2),
    (TOLD, [UNTOLD, UNTOLD], (200, TOLD), {"differs": 1}, 2),
    (TOLD, [UNTOLD, None], (200, TOLD), {"notice_differed": 1}, 2),
    (TOLD, [UNKNOWN, UNKNOWN], (200, TOLD), {"notice_unknown": 1}, 2),
    (GIVEN, [TOLD, GIVEN], (200, GIVEN), {"notice_unknown": 1}, 2),
    (GIVEN, [TOLD, TOLD], (200, GIVEN), {"notice_unknown": 1}, 2),
    (NO_ROOM, [UNLIKE, UNLIKE], (200, NO_ROOM), {"summary_unknown": 1}, 2),
    (TOLD, [WRONG], None, {"differs": 1}, 1),
], ids=["in time the second time", "never told", "no door", "never known", "named the second time",
        "never named", "another summary", "beside a wrong text"])
def test_a_read_is_repeated_once_for_its_notice_of_failed_saves(halves, worker, door, again, counts, asked):
    """Catches a core that never tells its caller of a failed save, and counts as equal to a worker that does."""
    halves.answer, halves.again = lambda attempt: door[len(halves.asked) - 1], again
    asyncio.run(halves.read(reply=worker))
    found = halves.counted()
    assert found["reads"] == 1 and len(halves.asked) == asked
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    assert ("notice" in found["blocks_a_switch"]) is (door == [UNTOLD, UNTOLD])
    if door == [WRONG]:
        assert found["parts_not_compared"] == {"save_notice": 1}
        assert found["not_wholly_compared"]["count"] == 1


def test_a_read_whose_marks_the_worker_no_longer_has_is_not_compared(halves, monkeypatch):
    """Catches equal replies that count although nobody knows whether both reads reached the receipts and the log."""
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: None)
    asyncio.run(halves.read())
    halves.answer = lambda attempt: mcp({**REPLY, "path": "Knowledge Base/Notes/Hidden.md"})
    asyncio.run(halves.read())
    halves.answer = lambda attempt: WRONG
    asyncio.run(halves.read())
    halves.answer, halves.again = lambda attempt: UNTOLD, (200, TOLD)
    asyncio.run(halves.read(reply=TOLD))
    found = halves.counted()
    assert found["same"]["count"] == 0 and found["not_compared"] == {"marks_unknown": 1}
    assert found["blocks_a_switch"][:3] == ["governance", "truth", "notice"], "no mark excuses a difference"


def test_a_reply_that_no_shadow_could_judge_is_none_of_the_doors(halves, monkeypatch):
    """Catches a door that would serve a reply longer than the ingress copies, so that nobody ever compares one."""
    monkeypatch.setattr(read_door, "REPLY_BYTES", len(mcp(REPLY)))
    asyncio.run(halves.read())
    halves.answer = lambda attempt: mcp({**REPLY, "note": "one more"})
    asyncio.run(halves.read())
    found = halves.counted()
    assert found["same"]["count"] == 1 and found["handed_back"] == {"reply_too_large": {"count": 1, "share": 0.5}}


@pytest.mark.parametrize(("reason", "part"), [
    ("withheld", {read_door.mark({"kind": "withheld", "path": PAGE}): "withheld $.records[]"}),
    ("scrubbed", read_door.filtered({"note": "Authorization: Bearer x"}, {"note": "[blocked]"})),
])
def test_a_read_handed_back_for_what_only_the_door_kept_back_blocks_the_switch(halves, monkeypatch, reason, part):
    """Catches an engine that sends what the caller may not see, or a filter of the worker's that lets it pass, and
    a status that shows it as one more read for the worker."""
    def kept_back(attempt):
        attempt.reason, attempt.kept_back = reason, part

    async def scenario(left, **reply):
        halves.answer = kept_back
        monkeypatch.setattr(DOOR.link, "marks", lambda copy: left)
        await halves.read(**reply)
        return halves.counted()

    refused = mcp(None, error="Error calling tool 'read_page': NOT_FOUND: no such page")
    found = asyncio.run(scenario([*part, "heat:a"], reply=refused))
    unknown = ["not known yet: 0 of the 1000 comparisons that firm evidence has",
               "not known yet: 0 of the 100 different requests that firm evidence has"]
    assert found["blocks_a_switch"] == unknown and found["only_the_door_kept_back"] == 0
    busy = mcp(None, error="Error calling tool 'read_page': COLLECTION_STORE_BUSY: ask again")
    assert asyncio.run(scenario([], reply=busy))["blocks_a_switch"] == unknown, "the worker had no answer to compare with"
    found = asyncio.run(scenario(["heat:a"]))
    assert found["handed_back"] == {reason: {"count": 3, "share": 1.0}}
    assert found["blocks_a_switch"] == ["governance", *part.values(), *unknown] and found["only_the_door_kept_back"] == 1
    assert found["classes"]["only_the_door_kept_back"] == {"governance": 1, next(iter(part.values())): 1}
    assert "to weigh before a switch: governance differences; " in found["summary"]
    assert asyncio.run(scenario(None))["only_the_door_kept_back"] == 2


def test_only_the_owners_reads_leave_rows(halves):
    """Catches a caller without a login, or a restricted one that polls, who pushes the evidence out of the store."""

    def passed(attempt):
        attempt.reason = "not_owner" if not halves.owners else "args_unported"

    async def scenario():
        halves.answer = lambda attempt: mcp({**REPLY, "status": "draft"})
        await halves.read()
        halves.answer = passed
        await halves.read()
        halves.owners = False
        for _ in range(5):
            await halves.read(status=401)
            await halves.read(status=None)
        assert set(halves.counted()["handed_back"]) == {"args_unported"} and halves.counted()["not_an_owners_read"] == {}
        for _ in range(5):
            await halves.read()
        assert halves.counted()["not_an_owners_read"] == {"not_owner": 5} and halves.counted()["reads"] == 2
        halves.owners = True
        for _ in range(5):
            await halves.read()

    asyncio.run(scenario())
    found = halves.counted()
    assert found["handed_back"]["args_unported"]["count"] == 6 and found["reads"] == 7
    assert halves.shadow._connection.execute("SELECT COUNT(*) FROM reads").fetchone() == (7,)


@pytest.mark.parametrize(("word", "found"), [
    ("", (True, False, False)), (" again", (True, True, False)), (" anew", (True, True, True)), (" soon", (False, False, False)),
], ids=["a shadow", "a sample", "a second read", "no word of the door's"])
def test_the_worker_knows_a_read_that_only_the_door_asked_for_and_one_that_repeats_a_comparison(word, found):
    """Catches a caller's read that is taken for a second one: it would build a map and leave it unused."""
    seen = []

    async def app(scope, receive, send):
        seen.append((read_door.marking(), read_door.asked_again(), read_door.asked_anew()))

    header = (read_door.SHADOW_HEADER, f"{1:016x}{word}".encode())
    asyncio.run(read_door.DoorNoted(app)({"type": "http", "headers": [header]}, None, None))
    assert seen == [found] and not read_door.asked_again()


def test_a_worker_keeps_the_marks_of_a_read_until_no_door_can_ask(monkeypatch):
    """Catches a flood of reads that pushes out the marks of one, which the door then takes for a difference."""
    async def app(scope, receive, send):
        read_door.left_to_record("heat", paths=["a"])

    async def scenario():
        monkeypatch.setattr(read_door, "_left", type(read_door._left)())
        noted = read_door.DoorNoted(app)
        for number in range(200):
            await noted({"type": "http", "headers": [(read_door.SHADOW_HEADER, f"{number:016x}".encode())]}, None, None)
        assert read_door.marks_of(f"{0:016x}") == [read_door.mark({"kind": "heat", "paths": ["a"]})]
        monkeypatch.setattr(read_door, "SETTLE_SECONDS", -1)
        await noted({"type": "http", "headers": [(read_door.SHADOW_HEADER, f"{200:016x}".encode())]}, None, None)
        assert read_door.marks_of(f"{199:016x}") is None and read_door.marks_of(f"{200:016x}") is not None

    asyncio.run(scenario())


def test_a_door_that_is_late_three_times_in_a_row_rests_and_the_missed_reads_still_count(halves):
    """Catches a shadow that loads a machine it cannot keep up with, and one that hides the reads it skipped."""
    def late(attempt):
        attempt.started -= 2 * read_door.COPY_MS / 1000
        return mcp(REPLY)

    def unasked(attempt):
        attempt.reason = "engine_unavailable"

    async def scenario():
        halves.answer = late
        await halves.read()
        await halves.read()
        halves.answer = lambda attempt: mcp(REPLY)
        await halves.read()
        for answer in (late, unasked, late, unasked, late):
            halves.answer = answer
            assert await halves.read() is None, "two in a row are no reason"
        assert [await halves.read(), await halves.read()] == ["resting", "resting"]
        assert [await halves.read(status=401), await halves.read(status=None)] == ["resting", "resting"]
        found = halves.upstream.status()["shadow"]
        assert found["resting"]["reason"] == "deadlines"
        assert found["not_yet_counted"] == [{"command": "read_memory", "reason": "resting", "count": 2}]
        halves.upstream._shadow_rests["read_memory"].until = 0.0
        halves.answer = unasked
        assert await halves.read() is None, "it tries again after its rest"
        assert halves.upstream.status()["shadow"]["resting"] is None, "a read that no engine got begins no rest"
        halves.answer = lambda attempt: mcp(REPLY)
        assert await halves.read() is None
        assert halves.upstream.status()["shadow"]["not_yet_counted"] == []

    asyncio.run(scenario())
    found = halves.counted()
    assert found["reads"] == 12 and found["answered"]["count"] == 2
    assert {why: part["count"] for why, part in found["handed_back"].items()} == {
        "late": 5, "resting": 2, "engine_unavailable": 3}


def test_a_machine_short_of_memory_ends_the_shadow_before_the_engine_works(halves, monkeypatch):
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: True)

    async def scenario():
        await halves.read()
        assert await halves.read() == "resting"
        assert halves.upstream.status()["shadow"]["resting"]["reason"] == "memory"

    asyncio.run(scenario())
    assert halves.asked == [] and list(halves.counted()["handed_back"]) == ["memory"]


def test_a_short_stall_of_memory_costs_the_comparisons_one_minute(halves, monkeypatch):
    """Catches a rest that loses ten minutes of comparisons to one stall, and one that a stall that lasts does not renew."""
    short, passed = [True], [0.0]
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: short[0])
    monkeypatch.setattr(read_door_ingress, "time", SimpleNamespace(
        **{**vars(time), "monotonic": lambda: time.monotonic() + passed[0]}))

    async def scenario():
        await halves.read()
        passed[0] = 50
        assert await halves.read() == "resting"
        passed[0] = 61
        assert await halves.read() is None, "it looks again"
        passed[0] = 111
        assert await halves.read() == "resting", "the stall lasts, so it rests again"
        short[0], passed[0] = False, 122
        assert await halves.read() is None
        assert halves.upstream.status()["shadow"]["resting"] is None

    asyncio.run(scenario())
    assert halves.counted()["same"]["count"] == 1


def test_a_door_that_hangs_or_keeps_nothing_is_counted_by_the_ingress_once(halves, monkeypatch):
    """Catches a read that both processes count, or neither."""
    async def scenario():
        monkeypatch.setattr(read_door, "SETTLE_SECONDS", 0.2)
        halves.answer = lambda attempt: asyncio.Event().wait()  # it never answers
        await halves.read()
        monkeypatch.setattr(read_door, "SETTLE_SECONDS", 10)
        halves.answer = lambda attempt: mcp(REPLY)
        with monkeypatch.context() as patch:
            patch.setattr(halves.shadow, "keep", lambda *_, **__: 1 / 0)
            await halves.read()
        assert {row["reason"]: row["count"] for row in halves.upstream.status()["shadow"]["not_yet_counted"]} == {
            "door_silent": 1, "error": 1}

    asyncio.run(scenario())
    assert halves.counted() is None


def test_a_door_that_restarts_costs_the_shadow_reads_and_the_caller_nothing(halves):
    """Catches a caller who waits for a door that ends, or that its worker is too busy to renew, and a read lost with it."""
    async def scenario():
        during = asyncio.Event()

        async def ends(_scope, _receive, _send):
            during.set()
            raise httpx.RemoteProtocolError("the door ended")

        served, halves.gate = halves.gate, ends
        assert await halves.read() is None and during.is_set()
        halves.upstream.advertise(None)
        assert await halves.read() == "door_not_ready"
        assert {row["reason"]: row["count"] for row in halves.upstream.status()["shadow"]["not_yet_counted"]} == {
            "door_unreachable": 1, "door_not_ready": 1}
        halves.gate = served
        halves.upstream.advertise(None, DOOR.shadowed)
        assert await halves.read() is None

    asyncio.run(scenario())
    found = halves.counted()
    assert found["reads"] == 3 and found["same"]["count"] == 1
    assert {why: part["count"] for why, part in found["handed_back"].items()} == {"door_unreachable": 1, "door_not_ready": 1}


def test_the_canarys_reads_are_compared_and_never_counted_as_the_owners(halves):
    """Catches a share, or a number of distinct inputs, that the service's own probe made."""
    async def scenario():
        await halves.read(client=recall_canary.CANARY_CLIENT_NAME)
        halves.upstream.advertise(None, None)
        assert await halves.read(client=recall_canary.CANARY_CLIENT_NAME) == "door_not_ready"
        assert halves.upstream.status()["shadow"]["not_yet_counted"] == []

    asyncio.run(scenario())
    found = halves.counted()
    assert (found["reads"], found["distinct_inputs"], found["canary"]["same"]["count"]) == (0, 0, 1)


def test_no_copy_goes_out_while_the_door_is_away_or_full(halves):
    """Catches a comparison that no read gets any more while the recalls after a save wait for their turn."""
    def full_of(command):
        halves.upstream._copies.clear()
        halves.upstream._copies.update(
            {asyncio.create_task(asyncio.sleep(0)): command for _ in range(read_door_ingress.COPIES)})

    async def scenario():
        halves.upstream.advertise(None, None)
        assert await halves.read() == "door_not_ready"
        halves.upstream.advertise(None, DOOR.shadowed)
        full_of("read_memory")
        assert await halves.read() == "slots" and halves.upstream._unseen(read_door.RECALL) is None
        full_of(read_door.RECALL)
        assert halves.upstream._unseen(read_door.RECALL) == "slots" and await halves.read() is None

    asyncio.run(scenario())
    assert {why: part["count"] for why, part in halves.counted()["handed_back"].items()} == {"door_not_ready": 1, "slots": 1}


def test_the_size_of_a_reply_is_no_line_that_a_filter_took_out():
    """Catches a reply that counts as kept back by the door alone, a governance difference, because it names its size."""
    whole = {"body": "a\nb", "budget": {"limit_chars": 6000, "used_chars": 9, "serialized_chars": 20}}
    less = {"body": "a", "budget": {"limit_chars": 6000, "used_chars": 5, "serialized_chars": 12}}
    assert list(read_door.filtered(whole, less).values()) == [f"{read_door.FILTERED} $.body"]


# -- a recall over REST ------------------------------------------------------------------------------------------


def enveloped(data, **around) -> bytes:
    """The body of the REST facade's reply. ``data`` None is a refusal with the code ``error``."""
    if data is None:
        return json.dumps({"success": False, "error": {"code": around["error"], "message": "It says why."}}).encode()
    return json.dumps({"success": True, "data": data, **around}).encode()


@pytest.mark.parametrize(("worker", "door", "verdict", "classes"), [
    (enveloped(RECALL), enveloped(RECALL), "same", ()),
    (enveloped({**RECALL, "vocabulary_delta": WORDS}), enveloped(RECALL), "differs", ("$.reply.vocabulary_delta:missing",)),
    (enveloped(RECALL), enveloped({**RECALL, "limits": ["One."]}), "differs", ("$.reply.limits:extra",)),
    (enveloped(RECALL, reporting_detail="Be plain."), enveloped(RECALL), "differs", ("$.reply.*:missing",)),
    (enveloped(None, error="INVALID_ARGUMENT"), enveloped(RECALL), "differs", ("$.refused.INVALID_ARGUMENT:missing",)),
    (enveloped(None, error=read_door_shadow._BUSY), enveloped(RECALL), "worker_busy",
     (f"$.refused.{read_door_shadow._BUSY}",)),
], ids=["same", "told once", "another block", "another envelope", "a refusal", "a busy worker"])
def test_a_reply_over_rest_is_read_by_its_envelope(worker, door, verdict, classes):
    """Catches a judge that finds no reply in the envelope, one that does not look around the result, and a refusal that
    counts as a result."""
    found = compare(worker, door, recall=True, rest=True)
    assert found.verdict == verdict and set(classes) <= set(found.classes)
    assert verdict == "differs" or set(found.classes) == set(classes)


@pytest.mark.parametrize("body", [b"{}", b"[]", b'{"success": true}', b'{"success": false}', b'{"data": {}}', mcp(REPLY)])
def test_a_body_without_the_envelope_is_no_answer_over_rest(body):
    """Catches a reply that nobody could read and that counts as compared. The path says which form it is, not the body."""
    with pytest.raises(ValueError):
        read_door_shadow.Answer.read(body, rest=True)
    if body != mcp(REPLY):
        with pytest.raises((ValueError, AttributeError)):
            read_door_shadow.Answer.read(body)


HOOK_PATHS = ("/api/recall_context", "/api/activate_context")


@pytest.fixture
def hooks(halves, monkeypatch):
    """The two halves with a copy of each recall over REST, beside those of the MCP command."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "shadow")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST", "shadow")
    monkeypatch.setattr(DOOR, "shadowed", read_door_serve.shadowed())
    halves.upstream.advertise(None, DOOR.shadowed)

    def answers(body):
        def answer(attempt):
            attempt.command = read_door.RECALL_REST
            return body
        halves.answer = answer

    answers(enveloped(RECALL))
    halves.answers = answers
    halves.again = (200, enveloped(RECALL))
    return halves


def test_the_shadow_runs_a_recall_over_rest_and_counts_it_under_its_own_name(hooks):
    """Catches a hook's recall that nobody compares, a difference that nobody sees, and one of either surface that
    forbids the switch of the other."""
    async def scenario():
        for path in HOOK_PATHS:
            assert await hooks.read(enveloped(RECALL), path=path) is None
        assert len(hooks.asked) == 2
        hooks.answers(enveloped({**RECALL, "limits": ["One."]}))
        await hooks.read(enveloped(RECALL), path=HOOK_PATHS[0])
        await hooks.read(path="/api/read_page")

    asyncio.run(scenario())
    found = hooks.counted(read_door.RECALL_REST)
    assert (found["same"]["count"], found["differs"]["count"], found["handed_back"]) == (2, 1, {})
    assert "$.reply.limits:extra" in found["blocks_a_switch"]
    assert hooks.counted(read_door.RECALL) is None
    assert hooks.counted()["handed_back"]["surface"]["count"] == 1, "every other read over REST stays the worker's"


@pytest.mark.parametrize(("status", "body", "counts"), [
    (400, enveloped(None, error="INVALID_ARGUMENT"), "differs"),
    (503, enveloped(None, error=read_door_shadow._BUSY), "worker_busy"),
    (500, b"Internal Server Error", "worker_failed"),
    (500, enveloped(RECALL), "worker_failed"),
])
def test_a_refusal_over_rest_has_a_status_and_is_read_all_the_same(hooks, status, body, counts):
    """Catches a door that answers what the worker refuses, and that nobody sees because only a reply of 200 is read."""
    asyncio.run(hooks.read(body, status=status, path=HOOK_PATHS[0]))
    found = hooks.counted(read_door.RECALL_REST)
    assert (found["not_compared"].get(counts) or found[counts]["count"]) == 1, found


def test_what_only_the_door_kept_back_of_a_recall_over_rest_counts(hooks):
    """Catches a hidden page in the engine's reply that no count shows, because the worker's reply could not be read."""
    def answer(attempt):
        attempt.command, attempt.reason = read_door.RECALL_REST, "withheld"
        attempt.kept_back = {"withheld:x": "$.reply.map"}

    hooks.answer = answer
    asyncio.run(hooks.read(enveloped(RECALL), path=HOOK_PATHS[0]))
    found = hooks.counted(read_door.RECALL_REST)
    assert found["only_the_door_kept_back"] == 1 and found["blocks_a_switch"][0] == "governance"


@pytest.mark.parametrize(("worker", "door"), [
    ({"body": "generated_at: 2020Z"}, {"body": "generated_at: 2021Z"}),
    ({"rows": [{"generated_at": "2030-01-02T03:04:05Z"}]}, {"rows": [{"generated_at": "2031-01-02T03:04:05Z"}]}),
    ({"records": {"entries": [{"read_at": "2030-01-02T03:04:05Z"}]}}, {"records": {"entries": [{}]}}),
    ({"records": {"entries": [{"read_at": "broken"}]}}, {"records": {"entries": [{"read_at": None}]}}),
    ({"records": {"entries": [{"read_at": "2030-01-02T03:04:05Z", "summary": "Due 03:04, read at 03:04 UTC"}]}},
     {"records": {"entries": [{"read_at": "2030-01-02T04:05:06Z", "summary": "Due 04:05, read at 04:05 UTC"}]}}),
    ({"coverage": {"computed_at": "2030-01-02T03:04:05Z", "last_success": "unknown", "last_success_age_seconds": "unknown"}},
     {"coverage": {"last_success": "unknown"}}),
    ({"coverage": {"computed_at": "2030-01-02T03:04:05Z", "last_success": "2030-01-02T03:04:00Z", "last_success_age_seconds": 5}},
     {"coverage": {"computed_at": "2030-01-02T04:04:05Z", "last_success": "2030-01-02T03:04:00Z", "last_success_age_seconds": 3605}}),
    ({"disk_warning": "A queued save has waited 40 minutes."}, {}),
], ids=["body", "column", "missing", "invalid", "due", "coverage", "another hour", "warning"])
def test_a_clock_cannot_hide_a_fact(worker, door):
    assert compare(mcp(worker), mcp(door)).verdict == "differs"


@pytest.mark.parametrize(("worker", "door"), [
    (mcp(REPLY), mcp({"body": "A different answer"}, sse=True) + mcp(REPLY, sse=True)),
    (mcp(REPLY), mcp(REPLY, text=json.dumps(dict(reversed(REPLY.items()))))),
    (mcp(None, error="NOT_FOUND: missing"), mcp(None, error="NOT_FOUND: different reason")),
    (mcp(REPLY, wrapped=True), mcp(REPLY, wrapped=True).replace(b'"structuredContent": {', b'"structuredContent": {"more": 1, ')),
], ids=["earlier answer", "presentation order", "refusal detail", "extra wrapped field"])
def test_the_caller_sees_more_than_the_last_result(worker, door):
    assert compare(worker, door).verdict == "differs"


def test_stream_controls_and_messages_count_but_a_heartbeat_does_not():
    reply = mcp(REPLY, sse=True)
    ping = b": stream-ready\r\n\r\n"
    notice = b'data: {"jsonrpc":"2.0","method":"notifications/message","params":{"level":"info"}}\n\n'
    assert compare(mcp(REPLY), ping + reply).verdict == "same"
    assert compare(notice + reply, ping + notice + reply).verdict == "same"
    for changed in (reply + notice, b"id: another\n" + reply, b"retry: 300\n\n" + reply,
                    reply.replace(b'"id": 1', b'"id": 2'), mcp(dict(reversed(REPLY.items())))):
        assert compare(reply, changed).verdict == "differs"
    earlier = mcp({"path": HIDDEN}, sse=True)
    for worker in (reply, mcp(None, error="QUERY_BUSY: ask again")):
        assert "governance" in compare(worker, earlier + reply).classes


def test_the_envelope_cannot_impersonate_a_generated_field_or_a_repeated_result():
    worker = mcp(REPLY)
    message = json.loads(worker)
    for extra in ({"served_context_id": "extra"}, {"path": HIDDEN}):
        assert compare(worker, json.dumps({**message, **extra}).encode()).verdict == "differs"
    message["result"]["content"][0]["text"] = {"repeats": True}
    assert compare(worker, json.dumps(message).encode()).verdict == "differs"
    with pytest.raises(ValueError):
        compare(worker, worker.replace(b'"id": 1', b'"id": 2, "id": 1'))


@pytest.mark.parametrize("first", [WRONG, A_PAGE_TOO_MANY, UNTOLD], ids=["body", "page", "notice"])
def test_recovery_keeps_both_observations_and_never_earns_a_match(halves, monkeypatch, first):
    worker = TOLD if first == UNTOLD else mcp(REPLY)
    moves(monkeypatch, first != UNTOLD, False)
    halves.answer = lambda attempt: first if len(halves.asked) == 1 else worker
    halves.again = 200, worker
    asyncio.run(halves.read(reply=worker))
    found = halves.counted()
    assert found["reads"] == 1 and found["same"]["count"] == 0
    assert "governance" not in found["blocks_a_switch"] and found["undecided"] == (first == A_PAGE_TOO_MANY)
    assert found["not_wholly_compared"]["count"] == 1
    rows = halves.shadow._connection.execute("SELECT copy, verdict FROM reads ORDER BY id").fetchall()
    assert len(rows) == 2 and rows[0][0] != rows[1][0] and rows[1][1] == "same"


def test_a_cold_worker_checks_the_first_link_against_its_own_titles(halves, monkeypatch):
    monkeypatch.setattr(read_door_shadow, "moment", lambda root: ())
    cold = read_door.mark({"kind": read_door.COLD_TITLES})
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: [cold] if not halves.repeats else [])
    halves.again = 200, mcp({**REPLY, "body": SHOWN})
    halves.answer = lambda attempt: (mcp({**REPLY, "body": SHOWN.replace("Retry budget page", "Invented")})
                                      if len(halves.asked) == 1 else halves.again[1])
    asyncio.run(halves.read(reply=mcp({**REPLY, "body": STORED})))
    assert "truth" in halves.counted()["blocks_a_switch"]
    assert halves.counted()["not_wholly_compared"]["count"] == 1
    first, second = halves.shadow._connection.execute(
        "SELECT copy, retry_of, first_verdict, verdict FROM reads ORDER BY id")
    assert first[0] == second[1] and first[2:] == ("titles_unverified", "differs") and second[3] == "differs"


@pytest.mark.parametrize("wrong", [True, False], ids=["wrong", "right"])
def test_a_second_reply_after_an_upgrade_counts_for_the_release_that_gave_it(shadow, monkeypatch, wrong):
    """Catches a wrong reply that no count shows, because the read that it repeats belongs to the release before."""
    shadow.keep([Read("read_memory", copy="1" * 16, compared=Compared("store_moved", ("truth",)), input="a")], [])
    monkeypatch.setattr(read_door_shadow, "__version__", "99.0.0")
    second = Compared("differs", ("truth", "$.reply.body:value")) if wrong else Compared("same")
    shadow.keep([Read("read_memory", copy="2" * 16, compared=second, input="a")], [], retry_of="1" * 16)
    found = shadow.summary()["read_memory"]["this_release"]
    assert found["answers"] == found["compared"] == found["distinct_inputs"] == 1
    assert found["differs"]["count"] == wrong and ("truth" in found["blocks_a_switch"]) is wrong
    # A third copy of that request is a repeat within this release, and counts no more.
    shadow.keep([Read("read_memory", copy="3" * 16, compared=Compared("same"), input="a")], [], retry_of="2" * 16)
    assert shadow.summary()["read_memory"]["this_release"]["answers"] == 1


def test_titles_that_nobody_could_check_are_no_difference_of_their_own(shadow):
    """Catches a page whose titles stay unchecked beside a told difference, and which then blocks as an unknown class."""
    shadow.keep([Read("read_memory", compared=Compared("differs", ("notice", "titles_unverified")))], [])
    found = shadow.summary()["read_memory"]
    assert "notice" in found["blocks_a_switch"] and "titles_unverified" not in found["blocks_a_switch"]
    assert found["compared"] == 0 and found["not_wholly_compared"]["count"] == 1


@pytest.mark.parametrize(("extra", "unchecked"), [
    (Read("read_memory", compared=Compared("titles_unverified")), 1),
    (Read("read_memory", compared=Compared("same", ("not_compared:upkeep", "not_compared:episode_due"))), 1),
    (Read("read_memory", compared=Compared("worker_busy")), 1),
    (Tally("read_memory", read_door.MISSED_SAMPLE + "memory"), 1),
    (Read("read_memory", reason="late"), 0),
    (Tally("read_memory", "slots"), 0),
], ids=["cold", "partial", "busy", "lost sample", "late", "no room"])
def test_an_answer_that_nobody_checked_counts_once_and_a_read_that_python_answered_does_not(shadow, extra, unchecked):
    """Catches an answer with a part left out that earns a match, and a hand-back that makes every switch impossible."""
    shadow.keep(reads("same", 999) + reads("differs", 1, "$.reply.hits[].signals.vector_score:last_place"), [])
    kept = ([extra], []) if isinstance(extra, Read) else ([], [extra])
    shadow.keep(*kept)
    found = shadow.summary()["read_memory"]["this_release"]
    assert not found["blocks_a_switch"] and found["same"]["count"] == 999 and found["compared"] == 1000
    assert found["not_wholly_compared"]["count"] == unchecked and found["answers"] == 1000 + unchecked
    for _ in range(111):
        shadow.keep(*kept)
    assert bool(shadow.against("read_memory")) == bool(unchecked)


def test_a_new_judge_starts_clean_even_in_the_same_release(vault, monkeypatch):
    with closing(Shadow(vault)) as store:
        store.keep(reads("same", 1000), [Tally("read_memory", "late")])
        assert not store.against("read_memory")
        store._connection.executescript("""
            INSERT INTO tallies VALUES ('old', 'read_memory', 0, '', 'same', '', 1, 2000);
            ALTER TABLE reads DROP COLUMN judge;
        """)
    with closing(Shadow(vault)) as store:
        assert store._connection.execute("SELECT COUNT(*) FROM reads").fetchone() == (1000,)
        assert store._connection.execute("SELECT count FROM tallies").fetchone() == (2000,)
        assert store.against("read_memory")
        # A previous version still has rolled up rows. It cannot grant or forbid a switch of this one.
    monkeypatch.setattr(read_door_shadow, "JUDGE", read_door_shadow.JUDGE + 1)
    monkeypatch.setattr(read_door_shadow, "KEPT_ROWS", 2)
    with closing(Shadow(vault)) as store:
        store.keep(reads("same", 3), [Tally("read_memory", "slots")])
        found = store.summary()["read_memory"]["this_release"]
        assert found["judge"] == read_door_shadow.JUDGE
        assert found["answers"] == 3 and found["same"] == {"count": 3, "share": 1.0}
        assert found["not_wholly_compared"] == {"count": 0, "share": 0.0}
        assert found["distinct_inputs"] == 2 and store.handed_back()[0]["reason"] == "slots"


def test_retries_keep_the_first_timing_and_spend_one_place_after_rotation(shadow, monkeypatch):
    shadow.keep([Read("record_memory", copy="early", compared=Compared("store_moved"),
                      worker_ms=100, door_ms=200, input="early")], [])
    shadow.keep([Read("record_memory", copy="late", compared=Compared("same"),
                      worker_ms=1, door_ms=2, input="late")], [], retry_of="early")
    found = shadow.summary()["record_memory"]
    assert found["ms"]["worker"]["p50"] == 100 and found["ms"]["door"]["p50"] == 200
    assert found["distinct_inputs"] == found["compared"] == 0
    monkeypatch.setattr(read_door_shadow, "KEPT_ROWS", 0)
    shadow.keep([], [])
    found = shadow.summary()["record_memory"]
    assert found["answers"] == 1 and found["not_wholly_compared"] == {"count": 1, "share": 1.0}


@pytest.mark.parametrize("later", ["ready", "still cold", "changed", "lost", "picture", "wrong picture"])
def test_only_the_workers_current_table_can_confirm_a_title(halves, monkeypatch, later):
    from evermatter import vault

    stored = "[[Knowledge Base/Notes/rope#Size|size]]"
    resolver = vault.WikilinkResolver.from_entries(halves.vault, [("Knowledge Base/Notes/rope.md", "Rope guide")])
    shown = vault.render_title_links(stored, halves.vault, resolver=resolver).text
    assert shown == "[[Rope guide#Size|size]]"
    cold = read_door.mark({"kind": read_door.COLD_TITLES})
    monkeypatch.setattr(DOOR.link, "marks", lambda copy: [cold] if not halves.repeats or later == "still cold" else [])
    monkeypatch.setattr(read_door_shadow, "moment", lambda root: ())
    if later == "changed":
        moves(monkeypatch, False, False)
    if later == "lost":
        monkeypatch.setattr(DOOR, "hold", lambda copy, served: None)
    worker = {**REPLY, "body": stored}
    if "picture" in later:
        worker["pictures_unchecked"] = picture_pointers.NOT_READY
    warm = {**REPLY, "body": shown}
    halves.answer = lambda attempt: mcp(warm)
    halves.again = 200, mcp(worker if later == "still cold" else
                            {**warm, "pictures": [{"label": "Knot"}]} if later == "wrong picture" else warm)
    asyncio.run(halves.read(reply=mcp(worker)))
    found = halves.counted()
    assert len(halves.repeats) == 1 and found["same"]["count"] == 0
    assert found["python_cold_titles"]["count"] == int(later in ("ready", "picture"))
    assert found["differs"]["count"] == int(later == "wrong picture")
    if later in ("changed", "lost", "still cold"):
        assert found["not_compared"] == {"titles_unverified": 1}
