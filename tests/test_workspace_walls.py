"""A work context reads at most one walled matter, and the cell owns which one it holds.

govern-workspaces-and-releases tasks 1.4 and 1.9: a member who may read two walled matters selects one for each work
context, and that context then gets nothing of the other through search, recall, a page read or records. A binding
belongs to one actor, client, grant and context, lasts as long as its grant, and is never evicted to make room.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid

import pytest
from _public_call import public_call
from record_fixtures import FIXTURES
from test_governed_workspace_claims import LOGIN, TOKEN
from test_governed_workspace_claims import cell_app as cell_app
from test_governed_workspace_claims import gateway_key as gateway_key
from test_workspace_members import (
    ALICE,
    BOB,
    CONTEXT,
    OTHER_CONTEXT,
    RESIDUAL,
    SOLO,
    _deliver,
    _govern,
    _mcp,
    _outcome,
    _revision,
    _run,
)
from test_workspace_members import gateway as gateway
from test_workspace_members import membership_key as membership_key
from test_workspace_members import switched as switched
from test_workspace_members import unswitched as unswitched

from evermatter.governance import matter_bindings, policy
from evermatter.governance import principal as principal_module

MATTER_A = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
MATTER_B = "01ARZ3NDEKTSV4RRFFQ69G5FC2"
DIRECT_GRANT = LOGIN["grant_id"]
SECOND_GRANT = "2e5a7b3f-6c4d-4f8e-9a0b-1c2d3e4f5a6b"
THIRD_CONTEXT = "4b3a2918-0f1e-4d2c-9b8a-7f6e5d4c3b2a"
OTHER_PRODUCT = "https://other-product.example/oauth/metadata.json"
# Each matter keeps one records collection, a copy of the vehicle-maintenance fixture whose garage names the matter.
FLEETS = {MATTER_A: "49622075-9ff4-4660-9ab7-414854b5bca2", MATTER_B: "5a733186-0a05-4771-8ab8-525865c6cdb3"}
PAGES = {
    "Knowledge Base/Matters/alpha/harbour.md": "Harbour canary alpha: the berth plan for the first client.",
    "Knowledge Base/Matters/bravo/harbour.md": "Harbour canary bravo: the berth plan for the second client.",
    "Knowledge Base/Notes/harbour-open.md": "Harbour canary open: the shared berth calendar.",
}


def _audience(actor):
    return principal_module.normalize_audience(subject=actor, issuer=principal_module.MEMBER_ISSUER)


def _fleet(vault, folder, collection_id, garage):
    """A copy of the vehicle-maintenance collection with its own identities, whose rows name `garage`."""
    target = vault / "Knowledge Base/Records" / folder
    shutil.copytree(FIXTURES / "vehicle-maintenance", target)
    for path in target.rglob("*.md"):
        text = path.read_text(encoding="utf-8").replace(FLEETS[MATTER_A], collection_id)
        lines = [f"record_id: {uuid.uuid5(uuid.NAMESPACE_URL, folder + line)}" if line.startswith("record_id: ")
                 else line for line in text.split("\n")]
        path.write_text("\n".join(lines).replace("Northside Garage", garage), encoding="utf-8")


def _wall(vault):
    """Two walled matters, A and B, beside the residual scope; Alice may read all three, and Bob all but matter B.

    Each matter is one folder of pages and one records collection, and one page sits outside both.
    """
    _govern(vault)
    governance = vault / "Knowledge Base/_Governance"
    for scope_id, name, folder, garage in ((MATTER_A, "Matter A", "alpha", "Alpha Garage"),
                                           (MATTER_B, "Matter B", "bravo", "Bravo Garage")):
        _fleet(vault, f"{folder}-fleet", FLEETS[scope_id], garage)
        (governance / f"scopes/{folder}.yaml").write_text(
            f"governance_version: 1\nid: {scope_id}\nname: {name}\n"
            f"paths: [\"Matters/{folder}/**\", \"Records/{folder}-fleet/**\"]\n"
            "default_deny: true\nwalled: true\n", encoding="utf-8")
    (governance / "rules").mkdir(exist_ok=True)
    for rule_id, actor, scopes in (("01ARZ3NDEKTSV4RRFFQ69G5FD1", ALICE, f"{RESIDUAL}, {MATTER_A}, {MATTER_B}"),
                                   ("01ARZ3NDEKTSV4RRFFQ69G5FD2", BOB, f"{RESIDUAL}, {MATTER_A}")):
        (governance / f"rules/{actor}.yaml").write_text(
            f"governance_version: 1\nid: {rule_id}\nscope_ids: [{scopes}]\n"
            f"audience: \"{_audience(actor)}\"\nceiling: 6\n", encoding="utf-8")
    compiled = policy.load(vault)
    assert not compiled.blocked and compiled.default_closed
    assert {scope_id for scope_id, scope in compiled.scopes.items() if scope.walled} == {MATTER_A, MATTER_B}
    for path, text in PAGES.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text(f"---\ntype: note\n---\n{text}\n", encoding="utf-8")


@pytest.fixture
def walled(vault, switched, membership_key, gateway):
    """A switched cell at revision 5 with three members, two walled matters and one page in each and outside both."""
    _wall(vault)

    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 5))

    assert _run(switched, scenario).status_code == 200
    return switched


def _in(context, grant=DIRECT_GRANT):
    """The claims of a request in one work context of one grant."""
    return {"context_id": context, "grant_id": grant}


def _code(answer):
    """The refusal code in a tool's answer, or None for an answer that refuses nothing.

    A tool's own refusal comes back as an answer whose body is the error, not as a failed call.
    """
    body = json.loads(answer[1])
    return body["error"]["code"] if "error" in body else None


async def _select(client, gateway, actor, matter, context, *, request_id=100):
    return await _mcp(client, gateway, actor, 5, "memory_settings", {"matter": matter}, request_id=request_id, **context)


async def _observe(client, gateway, actor, context):
    """What one work context gets through search, recall and a read of each page, as one text."""
    seen = []
    search = await _mcp(client, gateway, actor, 5, "search_memory",
                        {"query": "harbour canary berth", "options": {"mode": "keyword"}, "limit": 10}, **context)
    seen.append(_outcome(search)[1])
    recall = await _mcp(client, gateway, actor, 5, "recall_context", {"turn": "harbour canary berth plan"}, **context)
    seen.append(_outcome(recall)[1])
    for path in PAGES:
        seen.append(_outcome(await _mcp(client, gateway, actor, 5, "read_page", {"page": path}, **context))[1])
    for fleet in FLEETS.values():
        seen.append(_outcome(await _mcp(client, gateway, actor, 5, "query_records", {"collection": fleet}, **context))[1])
    return "\n".join(seen)


# ---------------------------------------------------------------- task 1.4: one matter for each work context


@pytest.mark.parametrize("contexts", [
    # A direct connector's context is its grant, so each matter needs its own connection.
    (_in(DIRECT_GRANT, DIRECT_GRANT), _in(SECOND_GRANT, SECOND_GRANT)),
    # A trusted product declares a context for each conversation on one grant.
    (_in(CONTEXT), _in(OTHER_CONTEXT)),
], ids=["direct connector", "embedded product"])
def test_a_context_bound_to_one_matter_gets_nothing_of_the_other_that_the_member_may_also_read(
    walled, gateway, contexts
):
    """Catches a wall that the policy alone decides: Alice may read both matters, so without the binding a context
    that holds matter A would also search, recall, read and query the records of matter B."""
    in_a, in_b = contexts

    async def scenario(client):
        selected = [_outcome(await _select(client, gateway, ALICE, MATTER_A, in_a)),
                    _outcome(await _select(client, gateway, ALICE, MATTER_B, in_b, request_id=101))]
        return selected, await _observe(client, gateway, ALICE, in_a), await _observe(client, gateway, ALICE, in_b)

    selected, seen_in_a, seen_in_b = _run(walled, scenario)

    assert [_code(answer) for answer in selected] == [None, None], selected
    assert [text for text in ("canary alpha", "canary open", "Alpha Garage") if text not in seen_in_a] == []
    assert [text for text in ("canary bravo", "Bravo Garage") if text in seen_in_a] == []
    assert [text for text in ("canary bravo", "canary open", "Bravo Garage") if text not in seen_in_b] == []
    assert [text for text in ("canary alpha", "Alpha Garage") if text in seen_in_b] == []


async def _settings(client, gateway, actor, context, arguments=None, *, request_id=200):
    """The settings tool's answer in one work context: whether it failed, and its text."""
    return _outcome(await _mcp(client, gateway, actor, 5, "memory_settings", arguments or {}, request_id=request_id,
                               **context))


@pytest.mark.parametrize(("context", "fix"), [
    (_in(DIRECT_GRANT, DIRECT_GRANT), "Add a new connection"),
    (_in(CONTEXT), "Start a new conversation in the product"),
], ids=["direct connector", "embedded product"])
def test_a_bound_context_keeps_its_matter_and_the_refusal_names_how_to_work_in_another(walled, gateway, context, fix):
    """Catches a context that moves to another matter, which would carry what it read in one matter into the other."""

    async def scenario(client):
        first = await _settings(client, gateway, ALICE, context, {"matter": MATTER_A})
        again = await _settings(client, gateway, ALICE, context, {"matter": MATTER_A}, request_id=201)
        other = await _settings(client, gateway, ALICE, context, {"matter": MATTER_B}, request_id=202)
        shown = await _settings(client, gateway, ALICE, context, request_id=203)
        return first, again, other, shown

    first, again, other, shown = _run(walled, scenario)

    assert first == again and not first[0] and "Matter A" in first[1]
    assert _code(other) == "MATTER_ALREADY_SELECTED" and fix in other[1]
    assert json.loads(shown[1])["matter"]["selected"] == {"id": MATTER_A, "name": "Matter A"}


def test_an_unbound_context_sees_nothing_walled_and_everything_outside_the_walls(walled, gateway):
    """Catches a wall that holds only once a matter is selected: before it, the context would read both matters."""

    async def scenario(client):
        return await _observe(client, gateway, ALICE, _in(CONTEXT))

    seen = _run(walled, scenario)

    assert "canary open" in seen
    assert [text for text in ("canary alpha", "canary bravo", "Alpha Garage", "Bravo Garage") if text in seen] == []


def test_only_a_walled_matter_that_the_member_may_read_is_selectable(walled, gateway):
    """Catches a selection that grants reading: Bob may not read matter B, and the residual scope is no matter."""

    async def scenario(client):
        shown = await _settings(client, gateway, BOB, _in(CONTEXT))
        refused = [await _settings(client, gateway, actor, _in(CONTEXT), {"matter": matter}, request_id=210 + index)
                   for index, (actor, matter) in enumerate(((BOB, MATTER_B), (ALICE, RESIDUAL),
                                                            (ALICE, "01ARZ3NDEKTSV4RRFFQ69G5FZZ")))]
        return shown, refused, await _observe(client, gateway, BOB, _in(CONTEXT))

    shown, refused, seen = _run(walled, scenario)

    assert json.loads(shown[1])["matter"] == {"selected": None, "choices": [{"id": MATTER_A, "name": "Matter A"}]}
    assert [_code(answer) for answer in refused] == ["MATTER_NOT_SELECTABLE"] * 3
    assert "canary bravo" not in seen and "Bravo Garage" not in seen


def test_two_members_or_two_products_with_one_context_id_hold_separate_bindings(walled, gateway):
    """Catches a binding keyed by the context id alone: Bob, or Alice's other product, would inherit matter A."""
    other_product = {**_in(CONTEXT), "client_id": OTHER_PRODUCT}

    async def scenario(client):
        await _select(client, gateway, ALICE, MATTER_A, _in(CONTEXT))
        bob = await _settings(client, gateway, BOB, _in(CONTEXT))
        bob_seen = await _observe(client, gateway, BOB, _in(CONTEXT))
        moved = await _select(client, gateway, ALICE, MATTER_B, other_product, request_id=102)
        return bob, bob_seen, _outcome(moved), await _observe(client, gateway, ALICE, other_product), \
            await _observe(client, gateway, ALICE, _in(CONTEXT))

    bob, bob_seen, moved, product_seen, first_seen = _run(walled, scenario)

    assert json.loads(bob[1])["matter"]["selected"] is None
    assert "canary alpha" not in bob_seen and "Alpha Garage" not in bob_seen
    assert _code(moved) is None, moved
    assert "canary bravo" in product_seen and "canary alpha" not in product_seen
    assert "canary alpha" in first_seen and "canary bravo" not in first_seen


def test_at_the_live_bound_a_new_context_is_refused_and_every_live_binding_keeps_working(walled, gateway, monkeypatch):
    """Catches a bound met by eviction: the oldest conversation would lose its matter and read the next one's."""
    monkeypatch.setattr(matter_bindings, "MAX_LIVE", 2)

    async def scenario(client):
        await _select(client, gateway, ALICE, MATTER_A, _in(CONTEXT))
        await _select(client, gateway, ALICE, MATTER_B, _in(OTHER_CONTEXT), request_id=101)
        refused = _outcome(await _select(client, gateway, ALICE, MATTER_A, _in(THIRD_CONTEXT), request_id=102))
        return refused, await _observe(client, gateway, ALICE, _in(CONTEXT)), \
            await _observe(client, gateway, ALICE, _in(OTHER_CONTEXT))

    refused, first_seen, second_seen = _run(walled, scenario)

    assert _code(refused) == "MATTER_CONTEXTS_FULL" and "Reconnect the product" in refused[1]
    assert "canary alpha" in first_seen and "canary bravo" not in first_seen
    assert "canary bravo" in second_seen and "canary alpha" not in second_seen


def test_a_closed_context_serves_nothing_for_the_rest_of_the_grant_and_the_closed_bound_refuses_like_the_live_one(
    walled, gateway, monkeypatch
):
    """Catches a closed id that a product reuses: it would reopen as a fresh context and select another matter."""
    monkeypatch.setattr(matter_bindings, "MAX_CLOSED", 1)

    async def scenario(client):
        await _select(client, gateway, ALICE, MATTER_A, _in(CONTEXT))
        closed = await _settings(client, gateway, ALICE, _in(CONTEXT), {"close_context": True})
        after = [_outcome(await _mcp(client, gateway, ALICE, 5, "search_memory", {"query": "harbour"}, request_id=301,
                                     **_in(CONTEXT))),
                 await _settings(client, gateway, ALICE, _in(CONTEXT), {"matter": MATTER_B}, request_id=302)]
        full = [await _settings(client, gateway, ALICE, _in(OTHER_CONTEXT), {"matter": MATTER_B}, request_id=303),
                await _settings(client, gateway, ALICE, _in(OTHER_CONTEXT), {"close_context": True}, request_id=304)]
        return closed, after, full

    closed, after, full = _run(walled, scenario)

    assert _code(closed) is None, closed
    # The cell refuses the closed context before any tool runs, and that refusal carries its message alone.
    assert [(failed, "This conversation was closed" in text) for failed, text in after] == [(True, True)] * 2
    assert [_code(answer) for answer in full] == ["MATTER_CONTEXTS_FULL"] * 2


def test_a_direct_connector_cannot_close_its_context(walled, gateway):
    """Catches a close on the grant's own id, which would leave the connection serving nothing until it is removed."""

    async def scenario(client):
        return await _settings(client, gateway, ALICE, _in(DIRECT_GRANT, DIRECT_GRANT), {"close_context": True})

    answer = _run(walled, scenario)

    assert _code(answer) == "MATTER_CONTEXT_NOT_CLOSABLE" and "Remove the connection" in answer[1]


def test_a_binding_write_drops_only_the_records_of_grants_unseen_past_retention(vault, walled, gateway):
    """Catches a prune that trusts the file time, or reads the horizon backwards: it would evict a live grant."""
    now = int(time.time())
    matter_bindings.bindings_dir(vault).mkdir(parents=True, exist_ok=True)
    ended, recent = (matter_bindings.Holder(BOB, LOGIN["resource"], LOGIN["client_id"], grant)
                     for grant in (SECOND_GRANT, THIRD_CONTEXT))
    for holder, last_seen in ((ended, now - matter_bindings.RETENTION_SECONDS - 86400), (recent, now - 86400)):
        path = matter_bindings.record_path(vault, holder)
        path.write_text(matter_bindings.Record(holder, {}, frozenset({CONTEXT}), last_seen).stored(), encoding="utf-8")
        # Both files look old to the stat that skips recent records, so only the stored time decides.
        os.utime(path, (last_seen - 86400 * 400, last_seen - 86400 * 400))

    async def scenario(client):
        return _outcome(await _select(client, gateway, ALICE, MATTER_A, _in(CONTEXT)))

    assert _code(_run(walled, scenario)) is None
    assert sorted(path.name for path in matter_bindings.bindings_dir(vault).iterdir()) == sorted(
        holder.file_name for holder in (recent, matter_bindings.Holder(ALICE, LOGIN["resource"], LOGIN["client_id"],
                                                                       DIRECT_GRANT)))


def test_a_binding_in_use_survives_retention_though_its_matter_was_selected_before_the_window(
    vault, walled, gateway, monkeypatch
):
    """Catches retention that counts only selections: a conversation in daily use whose matter was selected more than
    RETENTION_SECONDS ago would lose its binding at the next binding write anywhere in the cell."""
    now = time.time()
    selected_at = now - matter_bindings.RETENTION_SECONDS - 30 * 86400
    used_at = now - 10 * 86400
    alice = matter_bindings.record_path(
        vault, matter_bindings.Holder(ALICE, LOGIN["resource"], LOGIN["client_id"], DIRECT_GRANT))

    def at(moment):
        monkeypatch.setattr(matter_bindings, "clock", lambda: moment)

    def last_written_at_the_selection():
        # The stat that skips recent records then reads this one, so only its stored last_seen can keep it.
        os.utime(alice, (selected_at, selected_at))

    async def reads_matter_a(client, request_id):
        answer = await _mcp(client, gateway, ALICE, 5, "read_page", {"page": "Knowledge Base/Matters/alpha/harbour.md"},
                            request_id=request_id, **_in(CONTEXT))
        return "canary alpha" in _outcome(answer)[1]

    async def scenario(client):
        at(selected_at)
        await _select(client, gateway, ALICE, MATTER_A, _in(CONTEXT))
        last_written_at_the_selection()
        at(used_at)
        used = await reads_matter_a(client, 400)
        last_written_at_the_selection()
        at(now)
        # Bob's selection writes his own record, and every binding write drops the records of ended grants.
        await _select(client, gateway, BOB, MATTER_A, _in(CONTEXT), request_id=401)
        return used, await reads_matter_a(client, 402)

    assert _run(walled, scenario) == (True, True)


def test_a_request_without_a_member_reads_a_walled_vault_as_before(vault, unswitched, membership_key, gateway):
    """Catches walls that reach the bare bearer: the owner's own connector would lose both matters."""
    _wall(vault)

    async def bearer(client, name, arguments, request_id):
        name, arguments = public_call(name, arguments)
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}}).encode()
        return _outcome(await client.post("/mcp", content=body, headers={
            "accept": "application/json, text/event-stream", "content-type": "application/json",
            "mcp-protocol-version": "2025-11-25", "authorization": f"Bearer {TOKEN}"}))

    async def scenario(client):
        await _deliver(client, gateway, _revision(membership_key, 1, SOLO))
        calls = [("search_memory", {"query": "harbour canary berth", "options": {"mode": "keyword"}, "limit": 10}),
                 *(("query_records", {"collection": fleet}) for fleet in FLEETS.values()),
                 ("memory_settings", {})]
        return [await bearer(client, name, arguments, index) for index, (name, arguments) in enumerate(calls, 1)]

    *seen, settings = _run(unswitched, scenario)

    text = "\n".join(answer for _, answer in seen)
    assert [text_ for text_ in ("canary alpha", "canary bravo", "Alpha Garage", "Bravo Garage") if text_ not in text] == []
    assert not settings[0] and "matter" not in json.loads(settings[1])


# The tenant boundary comes before any wall: a request whose tenant is not the revision's resolves to no audience,
# which tests/test_workspace_members.py::test_a_request_whose_tenant_is_not_the_revisions_tenant_resolves_to_no_audience
# already proves, so this module does not repeat it.
