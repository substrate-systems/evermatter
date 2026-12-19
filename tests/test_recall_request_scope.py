"""One recall request decides on one policy and keeps its own readers and answers; the next request sees any change.

`activate_context`, `search` and `ask_memory` open `recall_scope.request()`. The store-mode cases run the real
dispatcher (`invoke_command`), so the request's pinned snapshot, its ownership finish and the terminal filter all
run. "Without the scope" is the same request with `recall_scope.request` replaced by a no-op, which is how every
recall ran before the scope existed.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_empty_policy_admission_receipts import store_vault  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_recent_promotions import _as
from test_vault_store_bypass_writers import govern
from test_vault_store_migration import BETA, vault  # noqa: F401
from test_vault_store_read_surface import READ_INVOCATIONS, answer, clear_reader_caches, comparable
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vocabulary_delta import _keys, _promote
from test_vocabulary_registries import _served

from evermatter import delete_file, recall_scope, schema
from evermatter.collection_store import connection
from evermatter.governance import egress, lifecycle
from evermatter.governance import policy as policy_module
from evermatter.governance.principal import request_scope
from evermatter.vault_store import read

stored, writer, served = read_write.stored, read_write.writer, write_path.served


@pytest.fixture(autouse=True)
def released_task_context(monkeypatch):
    """Activation prepares a restricted caller's released task context, where by default it reports it unavailable."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")


#: One request per recall door, through the command that an MCP or REST door dispatches.
RECALLS = {
    "activate_context": {"turn": "What do we know about the lighthouse keeper and the tide table?", "max_chars": 8000},
    "search": {"query": "lighthouse tide"},
    "ask_memory": {"query": "lighthouse tide", "rerank": False},
}
CALLERS = {"owner": nullcontext, "external": lambda: request_scope(EXTERNAL)}
#: A selector line that withholds BETA from the external audience.
BETA_SELECTOR = f'paths: ["{BETA.removeprefix("Knowledge Base/")}"]'


def recall(root: Path, name: str) -> dict:
    clear_reader_caches(root)
    egress.clear_decision_memo()
    value = answer(READ_INVOCATIONS[name], root, RECALLS[name], schema.load_source_schema(root))
    assert "refusal" not in value and "exception" not in value, value
    return comparable(value, graph_root=root)


@contextmanager
def counted_policy_loads():
    """The policy loads that this thread validates from the files, in a one-element list."""
    count, real, thread = [0], policy_module._load_guarded, threading.get_ident()

    def load(vault_root):
        if threading.get_ident() == thread:
            count[0] += 1
        return real(vault_root)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(policy_module, "_load_guarded", load)
        yield count


def names(value: dict, rel: str) -> bool:
    return rel in json.dumps(value, default=str)


@pytest.mark.parametrize("name", list(RECALLS))
def test_a_recall_answers_every_caller_alike_with_and_without_its_scope(store_vault, monkeypatch, name):  # noqa: F811
    """A scope that changes an answer or a released set, for the owner or a caller from whom a page is withheld."""
    restrict_external(store_vault, BETA_SELECTOR)
    answers, loads = {}, {}
    for scoped in (False, True):
        with monkeypatch.context() as patch:
            if not scoped:
                patch.setattr(recall_scope, "request", nullcontext)
            for caller, scope in CALLERS.items():
                with scope(), counted_policy_loads() as count:
                    answers[scoped, caller] = recall(store_vault, name)
                loads[scoped, caller] = count[0]

    for caller in CALLERS:
        assert answers[True, caller] == answers[False, caller], caller
    # The comparison covers a withheld page: the owner is served BETA and the external caller never is.
    assert names(answers[True, "owner"], BETA)
    assert not names(answers[True, "external"], BETA)
    # Not vacuous: the scope is what differs, since the request loads the policy fewer times inside it.
    for caller in CALLERS:
        assert loads[True, caller] < loads[False, caller], loads


@pytest.mark.parametrize("name", list(RECALLS))
def test_a_policy_written_between_two_recalls_decides_the_second(store_vault, name):  # noqa: F811
    """A policy kept past the request that loaded it, which would serve a page that a new rule withholds."""
    with request_scope(EXTERNAL):
        before = recall(store_vault, name)
    restrict_external(store_vault, BETA_SELECTOR)
    with request_scope(EXTERNAL):
        after = recall(store_vault, name)
    assert names(before, BETA)
    assert not names(after, BETA)


def test_a_registry_promotion_between_two_recalls_reaches_the_second(tmp_path, monkeypatch):
    """A registry answer kept past its request, which would never tell a session about a new relation."""
    _vault, call = _served(tmp_path, monkeypatch)
    _as(monkeypatch, "session-b")
    first = call("recall_context", {"turn": "which relations exist in this vault?"})
    _as(monkeypatch, "session-a")
    _promote(call, "vault.hosts")
    _as(monkeypatch, "session-b")
    second = call("recall_context", {"turn": "which relations exist in this vault?"})
    assert "vault.hosts" not in _keys(first.get("vocabulary_delta"))
    assert _keys(second.get("vocabulary_delta")) == ["vault.hosts"]


def test_a_governed_deletion_inside_a_recall_request_is_what_its_next_read_sees(served, monkeypatch):
    """A request reader that holds its snapshot across the request's own write, or a kept answer that hides it.

    The same pooled reader serves a read before the deletion and one after it, so the second read proves that
    the reader held no transaction across the commit.
    """
    govern(served, BETA)
    # The readers themselves, not their ids: a closed reader's id can name the next one opened.
    lent: list[list[object]] = [[], [], []]  # before, during and after the deletion
    phase = [0]
    real_lend = connection.ReaderPool.lend

    @contextmanager
    def lend(self, **kwargs):
        with real_lend(self, **kwargs) as conn:
            if self is connection.request_pool(self.path):
                lent[phase[0]].append(conn)
            yield conn

    monkeypatch.setattr(connection.ReaderPool, "lend", lend)
    with recall_scope.request():
        assert read.page_exists(served, BETA)
        assert not lifecycle.is_tombstoned(served, BETA)
        phase[0] = 1
        result = delete_file.delete_file(served, path=BETA, confirm=True, force_orphan=True)
        phase[0] = 2
        assert not read.page_exists(served, BETA)
        assert read.page_exists(served, result.trash_path)
        assert lifecycle.is_tombstoned(served, BETA)
    assert any(after is before for before in lent[0] for after in lent[2]), lent
    # The request's readers close with it.
    assert connection.request_pool(connection.store_path(served)) is None
