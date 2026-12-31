"""What the check of a save says of the entry that decides who may read a page (`save_audit_scopes.Scopes.page`).

The core writes that entry in the save's own commit. The store's own writer stands in for the core, as in `test_save_check`,
and each test then leaves the entry that a right or a wrong core would have left. The names are invented.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import GAMMA, commit, core_save, figures, spoil
from test_save_audit_moves import harbour, vault_root  # noqa: F401
from test_save_audit_scopes import governed, page, passed  # noqa: F401
from test_save_check import _here, checked, switched_on  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import save_audit, save_audit_saves, save_audit_scopes, save_check, save_route
from evermatter.governance import membership, scope_sets
from evermatter.vault_store import derivation, rederive, scope_pass, sensitivity_lineage

pytestmark = pytest.mark.timeout(600)

STATE = "SELECT state FROM page_scope_set WHERE path = ?"
#: A video that is a part of a container, so that Python gives neither its page nor its frames an entry.
CHAIN = "Knowledge Base/Evidence/Video/chain.mp4"


def _settled(root, writer) -> None:  # noqa: F811
    derivation.drain(root, writer)
    passed(root, writer)


def _frame(harbour) -> tuple[str, str, str]:  # noqa: F811
    """A frame that the core saved and whose video the store does not have: its save, its page and the page of the video."""
    managed = harbour.sources.removesuffix("Sources/")
    video = f"{managed}Evidence/Video/harbour.mp4"
    path = f"{video}.frames/scene-001.jpg.md"
    save_route.switch(["create_note"], "on")
    token = core_save(harbour.root, harbour.writer, "create_note", path,
                      page("Harbour frame", "The tide table.", f"parent_media: {video}\n"))
    _settled(harbour.root, harbour.writer)
    assert rows(harbour.root, STATE, path) == [(scope_sets.UNRESOLVED,)]
    return token, path, f"{video}.md"


def _opened(writer, path: str, *parent: str) -> None:  # noqa: F811
    """Leave an entry of the page that lets every reader find it, taken from the page ``parent`` and its hash, or from none."""
    named, text = scope_sets._set_id(frozenset())
    came_from = parent or (None, None)
    spoil(writer,
          ("INSERT INTO scope_set(scope_set_id, scope_ids) VALUES (?, ?) ON CONFLICT DO UPDATE SET scope_ids = excluded.scope_ids",
           (named, text)),
          ("UPDATE page_scope_set SET state = 'resolved', scope_set_id = ?, inherit_path = ?, inherit_sha256 = ? WHERE path = ?",
           (named, *came_from, path)))


def _later(monkeypatch, token: str) -> None:
    """The time at which no page waits for its entry any longer."""
    now_ms = save_audit_saves.made_ms(token) + save_check.UNMADE_MS
    monkeypatch.setattr(save_check, "_now_ms", lambda: now_ms)


def _found(told: dict) -> list[tuple[str, str, set[str]]]:
    return [(each["token"], each["page"], {*each["classes"]}) for each in told["differences"]]


@pytest.mark.parametrize("is_late", [False, True], ids=["at once", "after a week"])
def test_a_page_that_the_core_opens_and_python_cannot_place_turns_its_command_off(harbour, monkeypatch, is_late):  # noqa: F811
    """Catches a check that reads an entry of the core as not made yet, because Python can make none that a reader takes. The
    page is then open to a reader whose access is limited, and after a week the status calls it closed."""
    root, writer = harbour.root, harbour.writer  # noqa: F811
    token, path, _video = _frame(harbour)
    _opened(writer, path)
    assert save_check._standing(root, [path]) == {path}, "readers go by this entry"
    if is_late:
        _later(monkeypatch, token)
    told = checked(root)
    assert _found(told) == [(token, path, {"page_scope_set.state:value", "page_scope_set.inherit_path:value", "scope_set.scope_ids:value"})]
    assert (told["scope_sets_waiting"], told["given_up"], save_route.state("create_note")) == (0, [], "off")
    assert "without the entry" not in told["summary"]


def test_a_page_that_the_core_opens_and_python_fails_at_turns_its_command_off(governed, writer, monkeypatch):  # noqa: F811
    """Catches a page that a reader whose access is limited finds on the word of the core alone, because Python fails at its entry.
    The pass takes the entry of the core for a current one, so only the check sees it, and the rebuild after the withdrawal
    closes the page (`test_save_rebuild`)."""
    save_route.switch(["create_note"], "on")
    token = core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table."))
    monkeypatch.setattr(save_audit, "_judge", _here)
    monkeypatch.setattr(membership, "evaluate_subject", lambda *_args: 1 // 0)
    _settled(governed, writer)
    assert save_check._standing(governed, [GAMMA]) == {GAMMA}, "readers go by this entry"
    told = checked(governed)
    assert _found(told) == [(token, GAMMA, {"page_scope_set.state:value", "scope_set.scope_ids:value"})]
    assert (told["scope_sets_waiting"], told["given_up"], save_route.state("create_note")) == (0, [], "off")


@pytest.mark.parametrize(("path", "text"), [
    pytest.param("Knowledge Base/_Schema/relations.yaml", b"schema_version: 1\nrelations: {}\nretired: []\n", id="a registry"),
    pytest.param("Knowledge Base/_Schema/invented-tides.json", b"{}\n", id="another file beside the registries"),
    pytest.param("Knowledge Base/Notes/Claim.md", page("Claim", "A mast.", "container_member: null\n"), id="a part of a container"),
    pytest.param(f"{CHAIN}.frames/scene-001.jpg.md", page("Scene", "A mast.", f"parent_media: {CHAIN}\n"), id="a frame of such a part"),
    pytest.param("Knowledge Base/Notes/Torn.md", b"---\ntitle: [\n---\nA mast.\n", id="a front matter that does not read"),
])
def test_a_page_that_never_gets_an_entry_waits_for_none(stored, writer, monkeypatch, path, text):  # noqa: F811
    """Catches a save that holds the whole core for up to a week, because its check waits for an entry that Python never makes.
    The pass of the scopes cannot say so before its end, and it waits for a registry whose file a person has yet to settle."""
    save_route.switch(["create_note"], "on")
    commit(writer, "a save of Python", f"{CHAIN}.md", page("Chain", "A film.", "container_member: null\n"))
    commit(writer, "a save of Python", "Knowledge Base/_Schema/source-kinds.yaml", b"schema_version: 1\n")
    token = core_save(stored, writer, "create_note", GAMMA, page("Gamma log", "The tide table."), beside={path: text})
    derivation.drain(stored, writer)
    assert scope_pass.settle(stored, writer, scope_pass.Retry()) == rederive.WAITING
    assert rows(stored, STATE, path) == []
    told = checked(stored)
    # The request asks for one page, so the check says of the other one that nobody asked for it, and no more.
    assert (told["scope_sets_waiting"], _found(told)) == (0, [(token, GAMMA, {"other_pages:created"})])
    assert told["commands"]["create_note"]["rows"] == figures(2)
    monkeypatch.setattr(save_check, "BEHIND_MS", -1)
    assert not save_check.holds(stored)


@pytest.mark.parametrize("is_made", [True, False], ids=["made anew", "never made"])
def test_an_entry_that_could_not_be_made_waits_until_python_tries_it_again(governed, writer, monkeypatch, is_made):  # noqa: F811
    """Catches a check that blames a right save because the entry of its page could not be made for a moment, and one that waits
    without an end for an entry that nobody makes, so that no list ever shows the page."""
    save_route.switch(["create_note"], "on")
    token = core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table."))
    _settled(governed, writer)
    spoil(writer, ("UPDATE page_scope_set SET state = 'unresolved', scope_set_id = NULL WHERE path = ?", (GAMMA,)))
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (1, [], "on")
    if is_made:
        passed(governed, writer)
    else:
        _later(monkeypatch, token)
    told = checked(governed)
    assert _found(told) == ([] if is_made else [(token, GAMMA, {"page_scope_set.state:value", "scope_set.scope_ids:value"})])
    assert (told["scope_sets_waiting"], save_route.state("create_note")) == (0, "on" if is_made else "off")


def test_an_entry_waits_while_the_classes_of_its_page_are_still_to_be_derived(governed, writer):  # noqa: F811
    """Catches a check that blames a right entry in the moment in which Python makes none, because it does not know yet which
    classes the page has. No reader takes the entry in that moment."""
    save_route.switch(["create_note"], "on")
    core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table."))
    _settled(governed, writer)
    spoil(writer, (f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)", (GAMMA,)))
    assert save_check._standing(governed, [GAMMA]) == set(), "no reader goes by this entry"
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (1, [], "on")
    spoil(writer, (f"DELETE FROM {sensitivity_lineage.OWED} WHERE key = ?", (GAMMA,)))
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (0, [], "on")


@pytest.mark.parametrize("is_late", [False, True], ids=["until it is derived", "a week at most"])
def test_a_right_entry_waits_while_python_has_yet_to_derive_the_page_that_it_comes_from(harbour, monkeypatch, is_late):  # noqa: F811
    """Catches a check that blames a frame which the core rightly placed by its video, because Python has yet to derive that
    video, a status that calls such a page closed, and an entry that stands and is let go unjudged."""
    root, writer = harbour.root, harbour.writer  # noqa: F811
    token, path, video = _frame(harbour)
    film = page("Harbour film", "The tide turns.")
    with monkeypatch.context() as queued:
        # The store took this save in and derives its page later. The entry of the frame then stands.
        queued.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, "a save of Python", video, film)
    _opened(writer, path, video, hashlib.sha256(film).hexdigest())
    assert save_check._standing(root, [path]) == {path}, "readers go by this entry"
    if is_late:
        _later(monkeypatch, token)
        told = checked(root)
        assert _found(told)[0][:2] == (token, path) and (told["scope_sets_waiting"], told["given_up"]) == (0, [])
        return
    told = checked(root)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (1, [], "on")
    assert f"Readers go by the entry of {json.dumps(path)} already" in told["summary"] and "without the entry" not in told["summary"]
    _settled(root, writer)
    told = checked(root)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (0, [], "on")
    assert rows(root, STATE, path) == [(scope_sets.RESOLVED,)] and told["commands"]["create_note"]["rows"]["checked"] == 1


def test_no_entry_is_blamed_while_the_store_is_behind_its_release(harbour):  # noqa: F811
    """Catches a check that blames the core right after an upgrade, when the facts that Python makes an entry from are still
    those of the release before."""
    root, writer = harbour.root, harbour.writer  # noqa: F811
    token, path, _video = _frame(harbour)
    _opened(writer, path)
    (now,), = rows(root, "SELECT value FROM store_meta WHERE key = ?", rederive.ADMISSION_VERSION)
    set_to = "UPDATE store_meta SET value = ? WHERE key = ?"
    spoil(writer, (set_to, ("0", rederive.ADMISSION_VERSION)))
    told = checked(root)
    assert (told["scope_sets_waiting"], told["differences"], save_route.state("create_note")) == (1, [], "on")
    spoil(writer, (set_to, (now, rederive.ADMISSION_VERSION)))
    assert _found(checked(root))[0][:2] == (token, path)


def test_a_policy_that_cannot_be_read_lets_no_page_go(governed, writer, monkeypatch):  # noqa: F811
    """Catches a page that is given up as one without an entry after a week in which nothing could tell whether it has one."""
    save_route.switch(["create_note"], "on")
    token = core_save(governed, writer, "create_note", GAMMA, page("Gamma log", "The tide table."))
    _settled(governed, writer)
    _later(monkeypatch, token)
    with monkeypatch.context() as unreadable:
        unreadable.setattr(save_audit_scopes, "observed", lambda _vault: None)
        told = checked(governed)
        assert (told["scope_sets_waiting"], told["given_up"], save_check.holds(governed)) == (1, [], True)
    told = checked(governed)
    assert (told["scope_sets_waiting"], told["given_up"], told["differences"], save_check.holds(governed)) == (0, [], [], False)
