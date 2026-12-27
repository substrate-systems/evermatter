"""Faults in the way of a save of the review state: what each guard of the engine's `review_state::state` is there for.

Each test says what it catches. The last two are about the mark for the vocabulary index.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_state_faults.py``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_review_state_generated import compared
from test_review_state_parity import (  # noqa: F401
    FEW,
    ITEM,
    OTHER,
    SIGNAL,
    Case,
    binary,
    decide,
    record,
    state,
    stored,
)
from test_review_state_writers import (
    OLD,
    Engine,
    engine_saves,
    new_vault,
    python_code,
    python_saves,
    temporaries,
)

from evermatter import deferred_index, review_state, vocabulary_review_index
from evermatter.vocabulary_state import VocabularyState

pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(120),
              pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

KEY = f"{ITEM}:{SIGNAL}"
UNSETTLED = [{"name": "0", "unsettled": True}]


# --- a save that is in place and not proven ------------------------------------------------------


def _exchanged_folder(path: Path) -> None:
    path.parent.rename(path.parent.with_name("moved"))
    path.parent.mkdir()


def _second_name(path: Path) -> None:
    os.link(path, path.with_name("second"))


@pytest.mark.parametrize(("point", "disturb"), [("staged", _exchanged_folder), ("renamed", _exchanged_folder), ("renamed", _second_name),
                                               ("renamed", Path.unlink)], ids=["folder_before", "folder_after", "second_name", "removed"])
@pytest.mark.parametrize("content", [None, OLD], ids=["first_file", "replacement"])
def test_a_new_file_that_nobody_can_read_back_is_unsettled(binary, tmp_path, content, point, disturb):  # noqa: F811
    """A person would be told "dismissed", and the item would be there again at the next look.

    Catches a last check of the folder that is left out (`publish`): the decision then lies in a folder that was moved
    away and is reported as saved. It also catches any of these ways that comes back as a refusal, after which Python
    would save the decision a second time."""
    store = new_vault(tmp_path / "vault", content)
    engine = Engine(binary, store, decide(), at=("stop", point)).stopped()
    disturb(store.path)
    engine.go_on()
    assert engine.ended() == UNSETTLED
    assert not store.path.exists() or store.path.stat().st_nlink == 2


# --- a writer that takes no lock -----------------------------------------------------------------


def test_a_state_that_was_changed_in_place_is_not_written_over(binary, tmp_path):  # noqa: F811
    """A person edits the file by hand, or a tool restores it in place, and the next decision silently takes that back.

    Catches a comparison in `publish` that looks at the file's number alone: the file is the same one, with other bytes."""
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "read")).stopped()
    number, edited = store.path.stat().st_ino, stored(state(later="edited by hand"))
    store.path.write_bytes(edited)
    assert store.path.stat().st_ino == number
    engine.go_on()
    assert engine.ended() == [{"name": "0", "refused": "state_changed"}]
    assert store.path.read_bytes() == edited
    assert not temporaries(store)


def test_a_first_file_does_not_replace_one_that_came_meanwhile(binary, tmp_path):  # noqa: F811
    """A person restores their decisions into a new vault, and the first decision made at that moment deletes them all.

    Catches a first file that is put in place by a rename that replaces (`install`)."""
    store = new_vault(tmp_path / "vault", None)
    engine = Engine(binary, store, decide(), at=("stop", "staged")).stopped()
    store.path.write_bytes(OLD)
    engine.go_on()
    assert engine.ended() == [{"name": "0", "refused": "publication"}]
    assert store.path.read_bytes() == OLD
    assert not temporaries(store)


def test_a_state_root_that_is_a_link_is_refused_as_python_refuses_it(binary, tmp_path):  # noqa: F811
    """A person whose state folders were moved behind a link would have decisions saved that Python will not read back.

    Catches an engine that follows a link at the folder that holds the vaults' state folders (`Folder::open`)."""
    store = new_vault(tmp_path / "vault")
    root = store.path.parent.parent
    moved = root.rename(root.with_name(f"{root.name}-moved"))
    root.symlink_to(moved)
    assert engine_saves(binary, store, decide()) == {"name": "0", "refused": "state_unsafe"}
    assert python_code(store, decide()) == "REVIEW_STATE_INVALID"
    assert store.path.read_bytes() == OLD


def test_the_first_day_that_retention_can_count_back_from_is_the_same_on_both_sides(binary, tmp_path):  # noqa: F811
    """A person whose machine has a clock of the year 2 gets a decision saved that Python refuses with an error.

    Catches a limit in `clock` that is one day off, to either side."""
    held, days = stored(state(records={f"{OTHER}:{n}": record() for n in range(4)})), review_state._LEDGER_RETENTION_DAYS
    cases = [Case(name, held, decide(now=f"{dt.date.fromordinal(day).isoformat()}T00:00:00+00:00"), FEW)
             for name, day in (("too_early", days), ("just_late_enough", days + 1))]
    tally, found = compared(cases, binary, tmp_path / "days")
    assert not found, found[0]
    assert tally["equal"] == 1 and tally["refused clock with Python"] == 1


# --- the mark for the vocabulary index, when another writer saves before Python publishes it -----


def _python_between(store: review_state.ReviewStateStore, _program: str) -> dict[str, Any] | None:
    python_saves(store, decide("reopen"))
    return None


def _engine_between(store: review_state.ReviewStateStore, program: str) -> dict[str, Any] | None:
    return engine_saves(program, store, decide("reopen"))["vocabulary"]


@pytest.mark.parametrize("between", [_python_between, _engine_between], ids=["python", "engine"])
@pytest.mark.parametrize("is_first", [True, False], ids=["first_file", "replacement"])
def test_a_mark_that_comes_late_never_makes_an_old_index_current(
        binary, tmp_path, is_first, between: Callable[[review_state.ReviewStateStore, str], dict[str, Any] | None]):  # noqa: F811
    """A person would see the vocabulary queue show a decision that was taken back since.

    The engine saves, another writer takes the decision back, and only then does Python publish the engine's mark. The
    index may say that it is warming. It must not say that it is current while it holds the decision that is gone.

    The price is asserted too: Python alone keeps the index current here, because it publishes inside the state lock. After
    a late mark the index stays warming until `rebuild_review_projection` runs, and later saves do not end that."""
    store = new_vault(tmp_path / "vault", None)
    vault = store.vault_root
    if not is_first:
        python_saves(store, decide(review_id=OTHER))
    bound = "INSERT INTO vocabulary_review_rows(ref, fingerprint, family, state, priority, view_json, origin_review_id, origin_fingerprint, revision) " \
            "VALUES ('exomem://a', 'b', 'c', 'pending', 0, '{}', ?, ?, 1)"

    def index(ask: Callable[[Any], Any]) -> Any:
        with contextlib.closing(deferred_index._connect(vault, create=True)) as conn, conn:
            vocabulary_review_index._ensure_schema(conn)
            return ask(conn)

    def is_fresh() -> bool:
        return index(lambda conn: vocabulary_review_index._fresh(conn, store.path))

    def publish(mark: dict[str, Any]) -> None:
        vocabulary_review_index.publish_delta(
            vault, store.load(), before_signature=mark["before"] and tuple(mark["before"]), after_signature=tuple(mark["after"]),
            vocabulary_refs=(), vocabulary_families=(), vocabulary_review_id=ITEM)

    def held() -> list[Any]:
        rows = index(lambda conn: conn.execute("SELECT origin_decision_json FROM vocabulary_review_rows").fetchall())
        return [json.loads(row[0]) for row in rows if row[0]]

    index(lambda conn: conn.execute(bound, (ITEM, SIGNAL)))
    assert is_first or is_fresh()
    late = engine_saves(binary, store, decide())["vocabulary"]
    assert KEY in store.load()["records"]
    other = between(store, binary)
    assert KEY not in store.load()["records"]
    if other is not None:  # the later save's mark arrives first
        publish(other)
    # The later save finds no index of the first file and starts one, which is current. The late mark then ends that too.
    assert is_fresh() is is_first
    publish(late)
    assert not is_fresh()
    python_saves(store, decide("reopen"))
    assert not is_fresh(), "a later save does not end the warming"
    VocabularyState(vault).rebuild_review_projection()
    assert is_fresh() and not held()
    for action in ("dismiss", "reopen"):  # Python alone
        python_saves(store, decide(action))
        assert is_fresh()


def test_marks_published_in_the_order_of_the_saves_keep_the_index_current(binary, tmp_path):  # noqa: F811
    """A person would find the vocabulary queue warming after two quick decisions.

    Python reads the state after the second save and publishes both marks in their order. Each `before` has to be the
    `after` of the save before it, or the second one is thrown away."""
    store = new_vault(tmp_path / "vault", None)
    first, second = (engine_saves(binary, store, decide(action))["vocabulary"] for action in ("dismiss", "competing"))
    assert first["before"] is None and second["before"] == first["after"]
    for mark in (first, second):
        vocabulary_review_index.publish_delta(
            store.vault_root, store.load(), before_signature=mark["before"] and tuple(mark["before"]), after_signature=tuple(mark["after"]),
            vocabulary_refs=(), vocabulary_families=(), vocabulary_review_id=ITEM)
    with contextlib.closing(deferred_index._connect(store.vault_root, create=True)) as conn:
        assert vocabulary_review_index._fresh(conn, store.path)
