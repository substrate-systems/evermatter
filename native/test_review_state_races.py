"""Another program that moves, links or saves the review state while the engine saves it.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_state_races.py``.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from test_review_state_parity import (  # noqa: F401
    ITEM,
    OTHER,
    SIGNAL,
    binary,
    decide,
    rules,
    state,
    stored,
)
from test_review_state_writers import (
    ANSWERS,
    CALLS,
    DRIVER,
    OLD,
    Engine,
    engine_saves,
    new_vault,
    place,
    python_code,
    python_saves,
    temporaries,
)

from evermatter import deferred_index, review_state, vocabulary_review_index

pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(120),
              pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

SAVED = f"{ITEM}:{SIGNAL}"


# --- a save beside another save or another tree --------------------------------------------------


def _exchange_the_root(store: review_state.ReviewStateStore) -> None:
    """Move the folder of all states away and put a copy in its place, as a restored backup does."""
    root = store.path.parent.parent
    moved = root.rename(root.with_name(f"{root.name}-moved"))
    shutil.copytree(moved, root)


def test_a_decision_is_not_reported_as_saved_in_a_root_that_was_moved_away(binary, tmp_path, monkeypatch):  # noqa: F811
    """A person dismisses an item, is told that it is dismissed, and the item is open again at the next look.

    The engine keeps the state's folder and that folder's parent open from the read to the publication, and compares only
    the folder's name in the open parent. When the parent itself was exchanged in between, the new file goes into the
    tree that was moved away and the answer is `Saved`. Python opens the root anew for the publication.
    """
    theirs = new_vault(tmp_path / "theirs")
    write = theirs._write

    def exchanged_first(payload: dict[str, Any], **more: Any) -> None:
        _exchange_the_root(theirs)
        write(payload, **more)

    monkeypatch.setattr(theirs, "_write", exchanged_first)
    python_saves(theirs, decide())
    assert SAVED in theirs.load()["records"]
    root = theirs.path.parent.parent
    shutil.rmtree(root.with_name(f"{root.name}-moved"))

    ours = new_vault(tmp_path / "ours")
    engine = Engine(binary, ours, decide(), at=("stop", "read")).stopped()
    _exchange_the_root(ours)
    engine.go_on()
    [answer] = engine.ended()
    assert SAVED in ours.load()["records"] or "reply" not in answer, "reported as saved, and not in the state"


def _is_fresh(store: review_state.ReviewStateStore) -> bool:
    with contextlib.closing(deferred_index._connect(store.vault_root, create=True)) as conn:
        return vocabulary_review_index._fresh(conn, store.path)


def _publish(store: review_state.ReviewStateStore, mark: dict[str, Any]) -> None:
    """The mark alone, as soon or as late as it comes."""
    vocabulary_review_index.publish_delta(
        store.vault_root, store.load(), before_signature=mark["before"] and tuple(mark["before"]), after_signature=tuple(mark["after"]),
        vocabulary_refs=(), vocabulary_families=(), vocabulary_review_id=ITEM)


def _receive(store: review_state.ReviewStateStore, mark: dict[str, Any]) -> None:
    """What the caller of the engine does with a mark: under the state lock, and only for the file that it speaks of."""
    with store.locked():
        if vocabulary_review_index._signature(store.path) == tuple(mark["after"]):
            _publish(store, mark)
        else:
            vocabulary_review_index.rebuild(store.vault_root, review_state_path=store.path, payload=store.load())


def test_the_vocabulary_index_stays_current_when_another_writer_saves_before_the_mark_is_published(binary, tmp_path):  # noqa: F811
    """Catches a list of vocabulary suggestions that says it is warming until somebody runs a repair command.

    Python publishes both signatures inside the state lock. The engine has given the lock back when it answers. A save
    of Python that comes first finds an index that is one file behind and marks it for a rebuild. The late mark alone
    does not lift that, so the caller rebuilds when the file is no longer the one of the mark (`_receive`).
    """
    alone = new_vault(tmp_path / "alone", None)
    for item in (OTHER, ITEM, "d4" * 12, "e5" * 12):
        python_saves(alone, decide(review_id=item))
    assert _is_fresh(alone)

    store = new_vault(tmp_path / "shared", None)
    python_saves(store, decide(review_id=OTHER))
    assert _is_fresh(store)
    mark = engine_saves(binary, store, decide())["vocabulary"]
    python_saves(store, decide(review_id="d4" * 12))
    _receive(store, mark)
    python_saves(store, decide(review_id="e5" * 12))
    assert _is_fresh(store), "the index waits for a rebuild by hand"


# --- changes to the engine that no other test noticed --------------------------------------------


def test_a_late_mark_never_makes_a_stale_index_look_current(binary, tmp_path):  # noqa: F811
    """Catches a mark of a first file that hides another writer's save: `before` is none, so Python starts the index anew."""
    store = new_vault(tmp_path / "vault", None)
    first = engine_saves(binary, store, decide())["vocabulary"]
    second = engine_saves(binary, store, decide("reopen"))["vocabulary"]
    assert second["before"] == first["after"]
    _publish(store, second)
    _publish(store, first)
    assert not _is_fresh(store)
    with store.locked():
        vocabulary_review_index.rebuild(store.vault_root, review_state_path=store.path, payload=store.load())
    assert _is_fresh(store)


def test_a_write_past_the_limit_on_file_size_is_refused_and_leaves_nothing(binary, tmp_path):  # noqa: F811
    """Catches an engine that the signal of a full quota ends, with its temporary file left behind."""
    limited = tmp_path / "limited"
    limited.write_text(f'#!/bin/sh\nulimit -f 8\nexec "{binary}" "$@"\n', encoding="utf-8")
    limited.chmod(0o755)
    large = stored(state(promotions={"pier log": {"text": "x" * 20_000}}))
    store = new_vault(tmp_path / "vault", large)
    assert Engine(str(limited), store, decide()).ended() == [{"name": "0", "refused": "publication"}]
    assert store.path.read_bytes() == large
    assert not temporaries(store)


def test_a_first_file_of_another_writer_is_not_written_over(binary, tmp_path):  # noqa: F811
    """Catches a first file that replaces the one that a writer without the lock made after the engine looked."""
    for point in ("read", "staged"):
        store = new_vault(tmp_path / point, None)
        engine = Engine(binary, store, decide(), at=("stop", point)).stopped()
        store.path.write_bytes(OLD)
        engine.go_on()
        assert engine.ended() == [{"name": "0", "refused": "state_changed" if point == "read" else "publication"}]
        assert store.path.read_bytes() == OLD
        assert not temporaries(store)


def test_a_state_that_was_changed_in_place_is_not_written_over(binary, tmp_path):  # noqa: F811
    """Catches a comparison by the file's number alone. The other writer keeps the file, and its size too."""
    changed = OLD.replace(b'"why": null', b'"why": true')
    assert len(changed) == len(OLD) and changed != OLD
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "read")).stopped()
    with store.path.open("r+b") as file:
        file.write(changed)
    engine.go_on()
    assert engine.ended() == [{"name": "0", "refused": "state_changed"}]
    assert store.path.read_bytes() == changed


def test_a_folder_that_was_exchanged_after_the_rename_is_unsettled(binary, tmp_path):  # noqa: F811
    """Catches a decision that is reported as saved in a folder that lost its name while it was flushed."""
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "renamed")).stopped()
    store.path.parent.rename(store.path.parent.with_name("moved"))
    store.path.parent.mkdir()
    engine.go_on()
    assert engine.ended() == [{"name": "0", "unsettled": True}]
    assert not store.path.exists()


def _asked_at(program: str, store: review_state.ReviewStateStore, file: Path, folder: Path, cwd: Path | None = None) -> dict[str, Any]:
    """The engine's answer for a state at any path."""
    calls = folder / f"calls-{uuid.uuid4().hex}.json"
    calls.write_text(json.dumps({"place": place(store) | {"file": str(file)}, "rules": rules(), "is_patient": False, "at": None, "order": None,
                                 "decisions": [["0", decide()]]}), encoding="utf-8")
    reader, writer = os.pipe()
    with os.fdopen(reader) as answers:
        try:
            subprocess.run([program, "--exact", DRIVER, "--ignored", "--nocapture"], pass_fds=(writer,), stdout=subprocess.DEVNULL,  # noqa: S603
                           env={**os.environ, CALLS: str(calls), ANSWERS: str(writer)}, timeout=30, check=True, cwd=cwd)
        finally:
            os.close(writer)
        return json.loads(answers.read())


def test_a_root_that_is_a_link_and_a_folder_on_another_filesystem_are_refused(binary, tmp_path):  # noqa: F811
    """Catches a state that is reached through a link or a mount where Python goes through neither."""
    store = new_vault(tmp_path / "vault")
    link = tmp_path / "link"
    link.symlink_to(store.path.parent.parent, target_is_directory=True)
    through = link / store.path.parent.name / store.path.name
    assert _asked_at(binary, store, through, tmp_path) == {"name": "0", "refused": "state_unsafe"}
    assert store.path.read_bytes() == OLD

    shared = Path("/dev/shm")  # noqa: S108
    if not shared.is_dir() or shared.stat().st_dev == shared.parent.stat().st_dev:
        pytest.skip("no mount below /dev")
    other = shared / f"review-state-{uuid.uuid4().hex}"
    try:
        assert _asked_at(binary, store, other, tmp_path) == {"name": "0", "refused": "state_unsafe"}
        assert not other.exists()
    finally:
        other.unlink(missing_ok=True)


def test_a_state_that_is_named_from_the_working_folder_is_refused(binary, tmp_path):  # noqa: F811
    """Catches a save that lands wherever the engine was started."""
    store = new_vault(tmp_path / "vault")
    root = store.path.parent.parent
    named = Path("..", root.name, store.path.parent.name, store.path.name)
    assert _asked_at(binary, store, named, tmp_path, cwd=root) == {"name": "0", "refused": "state_unsafe"}
    assert store.path.read_bytes() == OLD


def test_an_unsettled_save_stands_and_python_can_go_on(binary, tmp_path):  # noqa: F811
    """A receiver that asks what became of an unsettled save finds the decision by a plain read, once."""
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "flushed")).stopped()
    os.link(store.path, store.path.with_name("second"))
    engine.go_on()
    assert engine.ended() == [{"name": "0", "unsettled": True}]
    assert python_code(store, decide("reopen")) == "REVIEW_STATE_INVALID"
    store.path.with_name("second").unlink()
    assert store.load()["records"][SAVED]["action"] == "dismiss"
    python_saves(store, decide("reopen"))
    assert SAVED not in store.load()["records"]
