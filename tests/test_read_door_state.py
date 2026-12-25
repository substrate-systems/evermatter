"""The recall state that the worker sends its read door (``read_door_state``), message by message.

One process plays both here: ``Side`` keeps each one's own tables of what a caller was told.
"""

from __future__ import annotations

import io
import os
import socket
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace

import pytest

from evermatter import due_state_queue, episode_nudge, read_door_state, upkeep
from evermatter.collection_store import runtime

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

PIER, MAST = "Knowledge Base/Notes/Insights/pier rope.md", "Knowledge Base/Notes/Insights/mast rope.md"
CALLER = ("vault", "client", "caller")


class Side:
    """One process's tables of what its callers were told."""

    def __init__(self, monkeypatch):
        self.patch, self.episodes, self.days, self.vaults, self.seen = monkeypatch, {}, {}, {}, OrderedDict()

    def __enter__(self):
        self.patch.setattr(episode_nudge, "_STATE", self.episodes)
        self.patch.setattr(upkeep, "_LAST_SEEN", self.seen)
        self.patch.setattr(upkeep, "_KEY_DAY", self.days)
        self.patch.setattr(upkeep, "_VAULT_LAST", self.vaults)

    def __exit__(self, *_):
        pass

    def recalls(self):
        return self.episodes.get(CALLER, (0,))[0]


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """A worker's feed and a door's copy. ``sent()`` runs one pass and gives the number of entries that it carried."""
    facts = {"corpus": True, "dreamer": {"delivering": True, "failure": None}, "used": []}
    monkeypatch.setattr(read_door_state, "_FACTS", {name: lambda _root, name=name: facts[name] for name in facts})
    monkeypatch.setattr(read_door_state, "_held", 0.0)
    found = SimpleNamespace(
        facts=facts, due=None, worker=Side(monkeypatch), door=Side(monkeypatch), feed=read_door_state.Feed(tmp_path),
        copy=read_door_state.Copy())
    monkeypatch.setattr(due_state_queue, "published", lambda _root: found.due)

    def sent():
        with found.worker:
            message = b"".join(found.feed.look())
        if not message:
            return None
        with found.door:
            lines = io.BytesIO(message)
            assert found.copy.take(lines) and not lines.read()
        return (message.count(b"\n") - 1) // 2

    found.sent = sent
    return found


def due(txn=1, **families):
    points = SimpleNamespace(store="store:1", audit=txn, txn=txn)
    return {"version": 3, "claims": {"kept": ["a"]}, "categories": families}, points


def rows(name):
    return [{"ref": name, "text": "Two\nlines \u2028 \ud800"}]


def test_the_copy_is_the_workers_list_after_each_message(pair):
    """Catches an entry that stays due in the door after it was done, a list that is sent again whole for one save, and a
    save with nothing due in it that leaves the list behind the store."""
    first = {PIER: rows("pier"), MAST: rows("mast")}
    pair.due = due(predictions=first, recurring_outcomes={PIER: rows("again")})
    pair.sent()
    held, covers = pair.copy.due([PIER, "Knowledge Base/absent.md"])
    assert held == {"version": 3, "claims": {"kept": ["a"]},
                    "categories": {"predictions": {PIER: rows("pier")}, "recurring_outcomes": {PIER: rows("again")}}}
    assert covers == {"store": "store:1", "audit": 1, "txn": 1}
    assert pair.copy.due(None)[0]["categories"] == {"recurring_outcomes": {PIER: rows("again")}}
    assert pair.sent() is None, "nothing changed"
    pair.due = due(2, predictions={PIER: first[PIER]}, plan={MAST: rows("ends")}, recurring_outcomes={PIER: rows("again")})
    assert pair.sent() == 2, "what is gone and what came, and nothing else"
    assert pair.copy.due([PIER, MAST])[0]["categories"] == {
        "predictions": {PIER: rows("pier")}, "plan": {MAST: rows("ends")}, "recurring_outcomes": {PIER: rows("again")}}
    pair.due = (pair.due[0], due(3)[1])
    assert pair.sent() == 0 and pair.copy.due([])[1]["txn"] == 3
    pair.due = None
    pair.sent()
    assert pair.copy.due([PIER])[1] is None, "the engine refuses a list that covers no commit"
    pair.due = due(4, predictions=first)
    pair.sent()
    assert pair.copy.due([MAST]) == ({"version": 3, "claims": {"kept": ["a"]}, "categories": {
        "predictions": {MAST: rows("mast")}, "plan": {}, "recurring_outcomes": {}}}, {"store": "store:1", "audit": 4, "txn": 4})


def test_a_recall_of_either_process_counts_once(pair, tmp_path, monkeypatch):
    """Catches advice that comes too early because the door's recall counts twice, or never because a message of the
    worker's took the door's own count back."""
    monkeypatch.setattr(episode_nudge, "caller_key", lambda _root: CALLER)
    monkeypatch.setattr(upkeep, "delivery_key", lambda _root, _session: CALLER)
    pair.due = due()
    pair.sent()
    with pair.door:
        report = pair.copy.recalled(tmp_path, "a turn", None)
        assert report.pop("kind") == "recalled" and pair.door.recalls() == 1 and CALLER in pair.door.seen
    with pair.worker:
        episode_nudge.count(CALLER)
        episode_nudge.count(CALLER)
    pair.sent()
    assert pair.door.recalls() == 3, "the worker's two, and the door's own, which the worker did not have yet"
    with pair.worker:
        read_door_state.recalled(report)
        assert pair.worker.recalls() == 3 and pair.worker.seen[CALLER].seen == report["at"]
    pair.sent()
    assert pair.door.recalls() == 3
    with pair.worker:
        episode_nudge.count(CALLER)
    pair.sent()
    assert pair.door.recalls() == 4, "no report is counted again"


def test_only_a_recall_that_starts_a_sitting_counts_as_its_start(pair, tmp_path, monkeypatch):
    """Catches a hook's empty fetch that takes the start of the session, so that the first turn gets no upkeep item."""
    monkeypatch.setattr(episode_nudge, "caller_key", lambda _root: CALLER)
    monkeypatch.setattr(upkeep, "delivery_key", lambda _root, _session: CALLER)
    pair.due = due()
    pair.sent()
    with pair.door:
        assert pair.copy.recalled(tmp_path, "  ", None)["sitting"] is None
        assert not pair.door.seen and pair.door.recalls() == 1, "the advice counts it, as it does in the worker"
        assert pair.copy.recalled(tmp_path, "a turn", None)["sitting"] == list(CALLER)
    pair.facts["dreamer"] = {"delivering": False, "failure": None}
    pair.sent()
    with pair.door:
        assert pair.copy.recalled(tmp_path, "a turn", None)["sitting"] is None


def test_a_corpus_that_nothing_published_is_asked_for(pair, tmp_path, monkeypatch):
    """Catches a door that gives every recall back after a change of the access rules, until somebody saves a page, and
    a worker that reads the whole vault once a second."""
    asked = []
    monkeypatch.setattr(runtime, "request_corpus_warm", asked.append)
    pair.sent()
    assert not asked
    pair.facts["corpus"] = False
    pair.sent()
    pair.sent()
    assert asked == [tmp_path]
    monkeypatch.setattr(read_door_state, "CORPUS_SECONDS", -1.0)
    pair.sent()
    assert len(asked) == 2


def test_a_feed_that_no_longer_looks_names_no_state(pair, monkeypatch):
    """Catches a recall that is served from an old copy because the worker's own look hangs, and says nothing."""
    link = SimpleNamespace(state=None)
    monkeypatch.setattr(read_door_state, "COPY", pair.copy)
    assert pair.feed.newest() is None and not read_door_state.current(link)
    pair.due = due()
    pair.sent()
    link.state = pair.feed.newest()
    assert link.state == 1 and read_door_state.current(link)
    pair.due = due(2)
    with pair.worker:
        b"".join(pair.feed.look())
    link.state = pair.feed.newest()
    assert not read_door_state.current(link), "the message is still on its way"
    pair.feed._looked = time.monotonic() - 2 * read_door_state.PASS_SECONDS
    assert pair.feed.newest() is None


def test_nothing_follows_a_message_that_broke_off(pair, tmp_path, monkeypatch):
    """Catches a door that reads the next message as the rest of one that the worker could not finish."""
    monkeypatch.setattr(read_door_state, "PASS_SECONDS", 0.05)
    pair.due = due(predictions={PIER: [object()]})
    ours, theirs = socket.socketpair()
    worker = threading.Thread(target=read_door_state.serve, args=(ours, tmp_path), daemon=True)
    worker.start()
    theirs.settimeout(1)
    sent = b""
    with pytest.raises(TimeoutError):
        while True:
            sent += theirs.recv(1 << 16)
    assert sent.count(b'"number"') == 1 and read_door_state.newest() is None and worker.is_alive()
    theirs.close()
    worker.join(10)
    assert not worker.is_alive()


def test_the_worker_keeps_a_door_up_to_date_until_it_leaves(pair, tmp_path, monkeypatch):
    """Catches a pass that ends the feed for good when one look fails, and a worker that names a state for a door that is
    gone."""
    monkeypatch.setattr(read_door_state, "PASS_SECONDS", 0.05)
    monkeypatch.setattr(read_door_state, "COPY", None)
    fails = [OSError("the store is busy")]
    monkeypatch.setitem(read_door_state._FACTS, "corpus", lambda _root: not fails or (_ for _ in ()).throw(RuntimeError(fails.pop())))
    pair.due = due(predictions={PIER: rows("pier")})
    ours, theirs = socket.socketpair()
    worker = threading.Thread(target=read_door_state.serve, args=(ours, tmp_path), daemon=True)
    door = threading.Thread(target=read_door_state.follow, args=(theirs,), daemon=True)
    worker.start()
    door.start()

    def until(reached):
        deadline = time.monotonic() + 10
        while not reached():
            assert time.monotonic() < deadline
            time.sleep(0.01)

    until(lambda: read_door_state.COPY is not None and read_door_state.COPY.number)
    until(read_door_state.newest)
    assert read_door_state.due(tmp_path, [PIER])[0]["categories"]["predictions"] == {PIER: rows("pier")}
    pair.due = due(2, predictions={})
    until(lambda: read_door_state.COPY.due([PIER])[0]["categories"]["predictions"] == {})
    theirs.shutdown(socket.SHUT_RDWR)
    worker.join(10)
    door.join(10)
    assert not worker.is_alive() and not door.is_alive() and read_door_state.newest() is None
