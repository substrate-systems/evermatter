"""A service caller reads and writes owner memory only, through the `io.exomem/read_view` request metadata.

The served-door tests call the MCP door as a service caller does, with the view in the request metadata.
"""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastmcp import Client
from test_connector_boundary import PRIVATE, PUBLIC, configured_boundary  # noqa: F401

from evermatter import (
    capabilities,
    cell_identity,
    cli_ops,
    command_surface,
    commands,
    get_page,
    guarded_notes,
    semantic_writes,
    server,
    state_migration,
    writer_lease,
)
from evermatter.governance import connector_boundary, egress, policy, principal, read_view

pytestmark = pytest.mark.timeout(600)

VIEW = "owner_memory"
MEMORY_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FC0"
SCOPES = "Knowledge Base/_Governance/scopes"
#: Inside the view: the scope below selects the Insights folder.
INSIDE = "Knowledge Base/Notes/Insights/rrf-fusion-beats-score-normalization.md"
#: Outside the view, with a title no inside page shares.
OUTSIDE = "Knowledge Base/Notes/Patterns/circuit-breaker-for-downstream-failures.md"
OUTSIDE_TITLE = "circuit breaker downstream failures"
#: Outside both the view and the connector fixture's Notes scope.
ENTITY = "Knowledge Base/Entities/Concepts/Envelope.md"
TEXT = "## Observations\n\n- [finding] The harbour tide table shifts by an hour in spring.\n"
REVIEW_REASON = "The note stands alone in this vault."


#: A tag that the view scope excludes, so a note in the Insights folder can still lie outside the view.
OFF_VIEW = "off-view"


def _declare(vault: Path, paths: tuple[str, ...] = ("Notes/Insights/**",), *, scope_id: str = MEMORY_SCOPE,
             name: str = "memory") -> None:
    """The owner declares the owner-memory view with one scope, as a policy file holds it."""
    folder = vault / SCOPES
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        f"governance_version: 1\nid: {scope_id}\npaths: {json.dumps(list(paths))}\n"
        f"exclude: {{tags: [{OFF_VIEW}]}}\nserves_view: {VIEW}\n",
        encoding="utf-8",
    )


def _code(reply: dict) -> str | None:
    error = reply.get("error")
    return error.get("code") if isinstance(error, dict) else None


def _serve(scenario):
    """Run `scenario(call)` against one served door; `call` returns the reply and its result `_meta`."""

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            async def call(tool: str, arguments: dict, *, view: object = VIEW, key: str | None = None):
                meta = {}
                if view is not None:
                    meta[read_view.META_KEY] = view
                if key is not None:
                    meta[command_surface.MCP_IDEMPOTENCY_META_KEY] = key
                if tool in {"inspect_memory", "manage_memory"} or "." in tool:
                    door = tool if "." not in tool else (
                        "inspect_memory" if tool == "notes.read" else "manage_memory")
                    arguments = arguments if "." not in tool else {"operation": tool, "arguments": arguments}
                    tool = door
                result = await client.call_tool(tool, arguments, raise_on_error=False, meta=meta or None)
                payload = result.structured_content or {
                    "error": {"code": " ".join(getattr(block, "text", "") for block in result.content)}
                }
                return payload.get("result", payload), dict(result.meta or {})

            return await scenario(call)

    try:
        return asyncio.run(run())
    finally:
        writer_lease.reset_managers_for_tests()


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)


def _paths(reply: dict) -> list[str]:
    return [hit["path"] for hit in reply.get("hits", [])]


# --- Policy and ceiling -------------------------------------------------------------------------------


def _compiled(*scopes: str) -> policy.Policy:
    return policy.compile_documents({
        f"scopes/s{index}.yaml": text.encode("utf-8") for index, text in enumerate(scopes)
    })


def test_a_policy_compiles_with_no_one_or_two_serving_scopes():
    """Two scopes that serve one kind, so a view's membership depends on which one a reader picks first."""
    plain = f"governance_version: 1\nid: {MEMORY_SCOPE}\npaths: [\"Notes/**\"]\n"
    serving = plain + f"serves_view: {VIEW}\n"
    other = serving.replace(MEMORY_SCOPE, "01ARZ3NDEKTSV4RRFFQ69G5FC1").replace("Notes/**", "Log/**")
    none, one, two = _compiled(plain), _compiled(serving), _compiled(serving, other)
    assert read_view.serving_scope(none, VIEW) is None and not none.blocked
    assert read_view.serving_scope(one, VIEW) == MEMORY_SCOPE and read_view.declares_any(one)
    assert two.blocked and any(finding["code"] == "duplicate_serves_view" for finding in two.findings), two.findings
    # A reserved kind is not a kind this release serves, so a scope cannot declare it yet.
    reserved = _compiled(serving.replace(VIEW, "member"))
    assert reserved.blocked, reserved.findings


def test_the_view_narrows_the_owner_with_no_connector_configuration_and_follows_a_policy_edit(vault):
    """An owner fast path that releases an outside page under a view, or a membership memo that misses an edit."""
    _declare(vault)
    owner = principal.owner_principal(surface="mcp")
    with principal.request_scope(owner):
        assert not connector_boundary.ceiling(vault, owner).restricts
        assert not get_page.path_withheld(vault, OUTSIDE)
    viewed = owner.with_read_view(VIEW)
    with principal.request_scope(viewed):
        bound = connector_boundary.ceiling(vault, viewed)
        assert bound.restricts and bound.view == MEMORY_SCOPE
        assert not connector_boundary.unrestricted(vault, viewed)
        assert not get_page.path_withheld(vault, INSIDE)
        assert get_page.path_withheld(vault, OUTSIDE)
    _declare(vault, ("Notes/Insights/**", "Notes/Patterns/**"))
    with principal.request_scope(viewed):
        assert not get_page.path_withheld(vault, OUTSIDE)


def test_a_connector_restriction_and_the_view_combine(configured_boundary, vault):
    """A view that replaces a connector's denied scopes, so a fenced caller reads a denied page inside the view."""
    _, authenticate = configured_boundary
    _declare(vault, ("Notes/**",), name="memory")
    limited, full = (authenticate(client).with_read_view(VIEW) for client in ("limited", "full"))
    # Both pages lie in the view scope; the limited client's entry denies the private one.
    assert egress.quick_page_visible(vault, PUBLIC, principal=limited)
    assert not egress.quick_page_visible(vault, PRIVATE, principal=limited)
    assert egress.quick_page_visible(vault, PRIVATE, principal=full)
    assert not egress.quick_page_visible(vault, ENTITY, principal=full)


def test_decide_scopes_under_a_view_admits_no_row_outside_it(vault):
    """A structured collection decision that skips the view and admits a row of an outside scope."""
    _declare(vault)
    viewed = principal.owner_principal(surface="mcp").with_read_view(VIEW)
    compiled = policy.load(vault)
    with principal.request_scope(viewed):
        levels = {
            name: connector_boundary.decide_scopes(vault, viewed, scope_ids, compiled=compiled).level
            for name, scope_ids in (("inside", {MEMORY_SCOPE}), ("unscoped", set()),
                                    ("other", {"01ARZ3NDEKTSV4RRFFQ69G5FC1"}))
        }
    assert levels == {"inside": policy.DISCLOSURE_MAX, "unscoped": policy.DISCLOSURE_MIN,
                      "other": policy.DISCLOSURE_MIN}, levels


def test_a_view_write_keeps_the_writer_ceiling_and_requires_the_view_scope(configured_boundary, vault):
    """A view that widens what a fenced writer may write, or admits a page that the view cannot read back."""
    _, authenticate = configured_boundary
    authority = state_migration.assert_offline_migration_authority(source="isolated capture stop window")
    state_migration.arm_connector_boundary_offline(vault, authority=authority)
    _declare(vault, ("Notes/**",), name="memory")
    note, capture, log = ("Knowledge Base/Notes/new.md", "Knowledge Base/Capture/new.md", "Knowledge Base/Log/new.md")
    body = b"---\nproject: public-project\n---\nA new note.\n"

    def verdict(who, path):
        with principal.request_scope(who):
            try:
                connector_boundary.require_write(vault, path, content=body)
                connector_boundary.require_in_view(vault, path, content=body)
            except (ValueError, cli_ops.OpError) as error:  # a target refusal or a view refusal
                return str(error).split(":", 1)[0]
        return "admitted"

    full, limited = authenticate("full"), authenticate("limited")
    assert verdict(full.with_read_view(VIEW), note) == "admitted"
    assert verdict(full.with_read_view(VIEW), log) == "READ_VIEW_WRITE_OUTSIDE"
    # The fenced writer creates only in its capture folder, with the view as without it.
    assert verdict(limited.with_read_view(VIEW), note) == verdict(limited, note) == "WRITE_REFUSED"
    assert verdict(limited, capture) == "admitted"
    assert verdict(limited.with_read_view(VIEW), capture) == "READ_VIEW_WRITE_OUTSIDE"


# --- Binding, refusals and discovery -------------------------------------------------------------------


def test_a_call_without_the_key_binds_no_view_and_carries_no_echo(vault):
    """A server that binds a view nobody asked for, so a plain search loses pages, or echoes one."""
    _declare(vault)
    reply, meta = _serve(lambda call: call("search_memory", {"query": OUTSIDE_TITLE, "detail": "full"}, view=None))
    assert OUTSIDE in _paths(reply), reply
    assert read_view.META_KEY not in meta


@pytest.mark.parametrize("value", ["", ["owner_memory"], "team", "member", "public_knowledge"])
def test_an_unknown_reserved_or_malformed_view_refuses_before_the_leaf(vault, monkeypatch, value):
    """A reserved or malformed kind that reads as no view, so the caller receives a full owner read."""
    _declare(vault)
    ran = []
    monkeypatch.setattr(commands, "op_ask_memory", lambda *args, **kwargs: ran.append(1) or {})
    reply, meta = _serve(lambda call: call("search_memory", {"query": OUTSIDE_TITLE}, view=value))
    assert _code(reply) == "READ_VIEW_UNKNOWN", reply
    assert ran == [] and read_view.META_KEY not in meta


def test_a_view_that_no_scope_serves_refuses_rather_than_answering_empty(vault):
    """An undeclared view that answers an empty list, which the caller cannot tell from an empty view."""
    reply, meta = _serve(lambda call: call("search_memory", {"query": OUTSIDE_TITLE}))
    assert _code(reply) == "READ_VIEW_UNDECLARED", reply
    assert read_view.META_KEY not in meta


def test_a_search_under_the_view_echoes_it_and_returns_no_outside_page(vault):
    """An owner search that ranks an outside page, or a reply that the caller cannot confirm as viewed."""
    _declare(vault)

    async def scenario(call):
        full = await call("search_memory", {"query": OUTSIDE_TITLE, "detail": "full"}, view=None)
        viewed = await call("search_memory", {"query": OUTSIDE_TITLE, "detail": "full"})
        return full, viewed

    (full, full_meta), (viewed, meta) = _serve(scenario)
    # The full search ran first, so a cache keyed without the view would answer the view with it.
    assert OUTSIDE in _paths(full)
    assert meta.get(read_view.META_KEY) == VIEW, meta
    assert "error" not in viewed, viewed
    assert all(path.startswith("Knowledge Base/Notes/Insights/") for path in _paths(viewed)), viewed
    assert OUTSIDE.rsplit("/", 1)[1].removesuffix(".md") not in json.dumps(viewed)


@pytest.mark.parametrize(("tool", "arguments"), [
    ("inspect_memory", {"operation": "governance.list", "arguments": {}}),
    ("manage_memory", {"operation": "governance.propose", "arguments": {"documents": {}}}),
    ("inspect_memory", {"operation": "maintenance.audit", "arguments": {}}),
    ("recall_context", {"turn": "What do I know about retries?"}),
    ("read_page", {"page": INSIDE}),
    ("create_note", {"title": "Typed write under a view", "content": TEXT, "type": "insight"}),
    # The public tool that `capture_source` serves; a capture would file a Source outside any view scope.
    ("save_source", {"title": "Harbour tide report", "content": "The tide table shifts by an hour in spring."}),
    ("manage_memory", {"operation": "files.move", "arguments": {"old_path": INSIDE, "new_path": "Notes/moved.md"}}),
    ("search_memory", {"query": "retries", "more": "x"}),
    ("search_memory", {"query": "retries", "deep": True}),
])
def test_an_operation_that_does_not_declare_the_view_refuses_before_its_leaf(vault, tool, arguments):
    """An undeclared operation that answers or writes under a view it never applies."""
    _declare(vault)
    before = {path: path.read_bytes() for path in (vault / "Knowledge Base").rglob("*.md")}
    reply, meta = _serve(lambda call: call(tool, arguments))
    assert _code(reply) == "READ_VIEW_UNSUPPORTED", reply
    assert read_view.META_KEY not in meta
    assert {path: path.read_bytes() for path in (vault / "Knowledge Base").rglob("*.md")} == before


def test_a_prompt_or_resource_request_that_sends_the_view_refuses(vault):
    """A prompt or a resource read that answers past a view it never applies."""
    from mcp.shared.exceptions import MCPError

    _declare(vault)

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            meta = {read_view.META_KEY: VIEW}
            plain = await client.get_prompt("continue_adoption")
            with pytest.raises(MCPError, match="READ_VIEW_UNSUPPORTED"):
                await client.get_prompt("continue_adoption", meta=meta)
            with pytest.raises(MCPError, match="READ_VIEW_UNSUPPORTED"):
                await client.read_resource("evermatter://no-such-resource", meta=meta)
            return plain

    try:
        assert asyncio.run(run()).messages
    finally:
        writer_lease.reset_managers_for_tests()


def test_the_service_contract_lists_the_served_kinds(vault):
    """A contract that advertises the feature without the kinds, so a caller sends a kind the cell refuses."""
    declared = tuple(command for command in commands.PRODUCT_COMMANDS
                     if read_view.FEATURE in command.mcp_meta.get(capabilities.SERVICE_CAPABILITIES_META_KEY, ()))
    assert {command.name for command in declared} == {
        "ask_memory", "read_guarded_note", "create_guarded_note", "supersede_guarded_note",
        "set_guarded_note_status"}, declared
    surface = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=False,
        product_commands=tuple(command.name for command in declared), contributing_commands=declared,
    )
    contract = cell_identity.service_contract(surface)
    assert read_view.FEATURE in contract["operations"] and contract["read_views"] == [VIEW], contract


#: Options that leave one vector lane and no multiplier, so a hit's order is its cosine's order (design D12).
_COSINE_ORDER = {"mode": "vector", "graph": False, "rerank": False, "temporal": False,
                 "prefer_compiled": False, "prefer_active": False, "prefer_used": False}
#: A query that reads as temporal, so a recency lane would reorder it unless `temporal` is off.
_TEMPORAL_QUERY = "what changed last week"


def _index_cosines(vault: Path, warm_managed_cell, monkeypatch) -> dict[str, float]:
    """Give each Insights and Patterns note one chunk whose cosine to every query is known; outside notes rank first."""
    import numpy as np

    from evermatter import embeddings

    monkeypatch.setenv("EVERMATTER_VEC_BACKEND", "numpy")
    index = embeddings.get_embedding_index(vault)

    def vector(score: float):
        row = np.zeros(embeddings.VECTOR_DIM, dtype=np.float32)
        row[0] = score
        return row

    notes = sorted(path.relative_to(vault).as_posix() for folder in ("Insights", "Patterns")
                   for path in (vault / "Knowledge Base/Notes" / folder).glob("*.md"))
    cosines = dict(zip(notes, (0.62, 0.9, 0.7, 0.86, 0.95, 0.74, 0.8, 0.66, 0.92), strict=True))
    for path, cosine in cosines.items():
        index.upsert_file(path, ["passage"], np.stack([vector(cosine)]), 1)
    warm_managed_cell(vault)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS")
    monkeypatch.setattr(embeddings, "embed_texts", lambda *_args, **_kwargs: np.stack([vector(1.0)]))
    index.all_vectors()
    return cosines


def test_a_vector_search_under_the_view_returns_inside_hits_in_cosine_order_with_their_cosine(
    vault, warm_managed_cell, monkeypatch,
):
    """A view search that fuses or boosts its order, lets an outside page in, or drops the cosine a caller scales by."""
    _declare(vault)
    cosines = _index_cosines(vault, warm_managed_cell, monkeypatch)
    reply, meta = _serve(lambda call: call("search_memory", {
        "query": _TEMPORAL_QUERY, "detail": "full", "limit": 20, "options": _COSINE_ORDER}))
    inside = sorted((path for path in cosines if path.startswith("Knowledge Base/Notes/Insights/")),
                    key=cosines.__getitem__, reverse=True)
    assert meta.get(read_view.META_KEY) == VIEW and _paths(reply) == inside, reply
    # The cosine stays, and every other signal that a withheld page could have shaped is still stripped.
    assert [hit["signals"] for hit in reply["hits"]] == [
        {"vector_score": pytest.approx(cosines[path], abs=1e-4)} for path in inside], reply


def test_a_fenced_caller_without_a_view_still_receives_no_cosine(configured_boundary, vault, warm_managed_cell,
                                                                  monkeypatch):
    """The view's kept cosine leaking to every restricted caller, whose candidate window withheld pages shaped."""
    _, authenticate = configured_boundary
    _index_cosines(vault, warm_managed_cell, monkeypatch)
    ask = next(command for command in commands.PRODUCT_COMMANDS if command.name == "ask_memory")
    with principal.request_scope(authenticate("limited")):
        reply = writer_lease.invoke_command(ask, vault, query=_TEMPORAL_QUERY, detail="full", limit=20,
                                            **_COSINE_ORDER)
    assert reply["hits"], reply
    assert not any("vector_score" in hit.get("signals", {}) for hit in reply["hits"]), reply


def test_a_passage_search_under_the_view_refuses(vault):
    """A passage search that answers under a view, though its namespace authority is the whole vault."""
    _declare(vault)
    reply, meta = _serve(lambda call: call("search_memory", {"query": "retries", "options": {"result_level": "passage"}}))
    assert _code(reply) == "PASSAGE_AUTHORITY_REQUIRED", reply
    assert read_view.META_KEY not in meta


# --- The state floor -----------------------------------------------------------------------------------


def _recorded(vault: Path) -> bool:
    return state_migration.READ_VIEWS_COMPATIBILITY_ID in (state_migration.recorded_descriptor_ids(vault) or ())


def test_the_runtime_supports_and_recognizes_the_floor():
    """A floor this release records but then reads as an unknown family, so it refuses its own vault."""
    assert state_migration.READ_VIEWS_COMPATIBILITY_ID in state_migration.supported_state_compatibility_ids()
    physical, optional = state_migration.partition_state_descriptor_ids([state_migration.READ_VIEWS_COMPATIBILITY_ID])
    assert optional == {state_migration.READ_VIEWS_COMPATIBILITY_ID} and not physical


_SERVING = (f'governance_version: 1\nid: {MEMORY_SCOPE}\nname: Owner memory\n'
            f'paths: ["Knowledge Base/Notes/Insights/**"]\nserves_view: {VIEW}\n')
_PLAIN = _SERVING.replace(f"serves_view: {VIEW}\n", "")
_OTHER = (_PLAIN.replace(MEMORY_SCOPE, "01ARZ3NDEKTSV4RRFFQ69G5FC1").replace("Owner memory", "Patterns")
          .replace("Insights", "Patterns"))


def _govern(vault: Path, documents: dict[str, str]) -> dict:
    """Propose and commit `documents` as the owner, through the governance operations."""
    from evermatter import reserved_paths
    from evermatter.governance.tool import op_govern_memory

    with reserved_paths._owner_authority_scope("govern_memory"):
        proposal = op_govern_memory(
            vault, operation="propose", principal=principal.owner_principal(), intent="Serve owner memory",
            documents=documents, selector_paths=["Knowledge Base/Notes/**"], target_ceiling=6, duration="standing",
        )
        return op_govern_memory(vault, operation="commit", principal=principal.owner_principal(),
                                proposal_id=proposal["proposal_id"])


def _pend_governance_rollback(vault: Path) -> bytes:
    """Record a pending governance rollback in the state manifest; return the manifest's bytes before it."""
    from evermatter import state_paths

    state_dir = state_paths.vault_state_dir(vault)
    before = state_migration._manifest_path(state_dir).read_bytes()
    event, instance = "e" * 64, "f" * 32
    state_migration._write_manifest(state_dir, {**json.loads(before), "version": 2, "governance_rollback": {
        "operation": "governance_schema_v4_downmigration", "event_id": event, "phase": "complete",
        "plan_digest": "a" * 64, "target_digest": "b" * 64, "timestamp": 1, "d0": "c" * 64,
        "legacy_path": "Knowledge Base/.governance.sqlite", "stage_leaf": f".governance-v3-rollback-{event}.sqlite",
        "backup_reference": None, "backup_plan_digest": None, "source_store_digest": None,
        "schema_fence_generation": None, "d1": "d" * 64,
        "terminal": {"instance_id": instance, "seq": 2, "hash": "1" * 64, "byte_offset": 7,
                     "path": f"Knowledge Base/_Governance/events/{instance}/2026-08.jsonl"},
    }})
    return before


def test_the_floor_follows_the_last_serving_scope_through_each_commit(vault, monkeypatch):
    """A serving scope committed without its floor, which an older release then opens, or a floor left behind."""
    assert _govern(vault, {"scopes/owner-memory.yaml": _SERVING})["status"] == "committed"
    assert _recorded(vault)
    assert _govern(vault, {"scopes/patterns.yaml": _OTHER})["status"] == "committed"
    assert _recorded(vault)
    # A release whose catalog lacks the ID reads it as a family it does not know, so it refuses the vault.
    monkeypatch.setattr(state_migration, "_OPTIONAL_COMPATIBILITY_IDS",
                        state_migration._OPTIONAL_COMPATIBILITY_IDS - {state_migration.READ_VIEWS_COMPATIBILITY_ID})
    assert state_migration.READ_VIEWS_COMPATIBILITY_ID in state_migration.unrecognized_compatibility_ids(vault)
    monkeypatch.undo()
    assert _govern(vault, {"scopes/owner-memory.yaml": _PLAIN})["status"] == "committed"
    assert not _recorded(vault) and not read_view.declares_any(policy.load(vault))


def test_a_pending_rollback_refuses_a_first_serving_scope_but_not_its_removal(vault):
    """A first serving scope while the floor cannot be recorded, or a removal that a pending rollback strands."""
    from evermatter.governance.transaction import GovernanceError

    before = _pend_governance_rollback(vault)
    with pytest.raises(GovernanceError) as refused:
        _govern(vault, {"scopes/owner-memory.yaml": _SERVING})
    assert refused.value.code == state_migration.StateMigrationOfflineRequired.code
    assert read_view.serving_scope(policy.load(vault), VIEW) is None and not _recorded(vault)
    from evermatter import state_paths

    state_migration._write_manifest(state_paths.vault_state_dir(vault), json.loads(before))
    assert _govern(vault, {"scopes/owner-memory.yaml": _SERVING})["status"] == "committed" and _recorded(vault)
    _pend_governance_rollback(vault)
    # The removal commits; the floor it can no longer drop stays until a later commit without a view drops it.
    assert _govern(vault, {"scopes/owner-memory.yaml": _PLAIN})["status"] == "committed"
    assert not read_view.declares_any(policy.load(vault)) and _recorded(vault)


# --- Guarded notes under the view ----------------------------------------------------------------------


def _missing_alike(outside: dict, missing: dict, outside_path: str, missing_path: str) -> None:
    """The refusal for an outside page equals the refusal for a path that does not exist, path aside."""
    assert "error" in outside and "error" in missing, (outside, missing)
    assert json.dumps(outside).replace(outside_path, "<path>") == json.dumps(missing).replace(missing_path, "<path>")


def _notes(vault: Path) -> set[Path]:
    return set((vault / "Knowledge Base").rglob("*.md"))


def _commit_of(arguments: dict, preview: dict) -> dict:
    """The commit of a previewed draft: its arguments, the preview's draft and a stated relation review."""
    return {**arguments, **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
            "relation_review_reason": REVIEW_REASON}


async def _guarded_create(call, title: str, *, tags: list[str] | None = None, view: object = VIEW,
                          key: str | None = None):
    arguments = {"title": title, "text": TEXT, **({"tags": tags} if tags else {})}
    preview, _ = await call("notes.create", {**arguments, "validate_only": True}, view=view)
    if "draft_token" not in preview:
        return preview, None
    committed = await call("notes.create", _commit_of(arguments, preview), view=view, key=key)
    return preview, committed


async def _guarded_supersede(call, path: str, title: str, *, tags: list[str] | None = None, view: object = VIEW,
                             key: str | None = None):
    """Preview and commit a supersede of `path`; the commit's arguments, and its reply and echo."""
    read, _ = await call("notes.read", {"path": path}, view=view)
    arguments = {"path": path, "expected_hash": read["content_hash"], "note_type": "insight", "title": title,
                 "text": TEXT, **({"tags": tags} if tags else {})}
    preview, _ = await call("notes.supersede", {**arguments, "validate_only": True}, view=view)
    assert "draft_token" in preview, preview
    commit = _commit_of(arguments, preview)
    return commit, await call("notes.supersede", commit, view=view, key=key)


def _tag(path: Path, tag: str) -> None:
    """An editor tags a note, outside every write door."""
    text = path.read_text(encoding="utf-8")
    assert "\ntags: []\n" in text
    path.write_text(text.replace("\ntags: []\n", f"\ntags: [{tag}]\n", 1), encoding="utf-8")


def test_a_guarded_create_inside_the_view_commits_and_one_outside_refuses_in_preview(vault):
    """A view write that files a note where the view cannot read it back, a preview that passes what the commit
    refuses, or a name's view tag reported as a number added for another page."""
    _declare(vault)

    async def scenario(call):
        inside = await _guarded_create(call, "Harbour tide shift")
        outside = await _guarded_create(call, "Harbour tide drift", tags=[OFF_VIEW])
        arguments = {"title": "Harbour tide turn", "text": TEXT}
        preview, _ = await call("notes.create", {**arguments, "validate_only": True})
        elsewhere, _ = await call("notes.create", _commit_of(arguments, preview), view=None)
        return inside, outside, elsewhere

    before = _notes(vault)
    inside, (refused, never), elsewhere = _serve(scenario)
    assert inside[1] is not None, inside
    preview, (created, meta) = inside
    assert "error" not in preview and created["already_committed"] is False, created
    assert meta.get(read_view.META_KEY) == VIEW
    assert created["path"].startswith("Knowledge Base/Notes/Insights/"), created
    assert _code(refused) == "READ_VIEW_WRITE_OUTSIDE" and never is None, refused
    assert _notes(vault) - before == {vault / created["path"], vault / elsewhere["path"]}
    # Previewed under the view, committed with or without it: the name carries the tag and no number.
    assert not [w for w in created["warnings"] + elsewhere["warnings"] if "FILENAME_ADJUSTED" in w], (created, elsewhere)


def test_a_supersede_whose_successor_leaves_the_view_refuses_and_changes_nothing(vault):
    """A supersede under a view that retires an inside note in favour of one the view cannot read."""
    _declare(vault)
    before = {path: path.read_bytes() for path in _notes(vault)}

    async def scenario(call):
        read, _ = await call("notes.read", {"path": INSIDE})
        arguments = {"path": INSIDE, "expected_hash": read["content_hash"], "note_type": "insight",
                     "title": "Rank fusion revisited", "text": TEXT, "tags": [OFF_VIEW]}
        return await call("notes.supersede", {**arguments, "validate_only": True})

    refused, meta = _serve(scenario)
    assert _code(refused) == "READ_VIEW_WRITE_OUTSIDE", refused
    assert read_view.META_KEY not in meta
    assert {path: path.read_bytes() for path in _notes(vault)} == before


def test_a_status_change_inside_the_view_commits_and_echoes_the_view(vault):
    """A view status change that the write checks refuse although its note stays in the view."""
    _declare(vault)

    async def scenario(call):
        read, _ = await call("notes.read", {"path": INSIDE})
        return await call("notes.set_status", {"path": INSIDE, "expected_hash": read["content_hash"],
                                               "status": "draft", "why": "Park it."})

    changed, meta = _serve(scenario)
    assert changed["status"] == "draft", changed
    assert meta.get(read_view.META_KEY) == VIEW


def test_a_guarded_read_or_write_of_an_outside_note_answers_as_a_missing_one(vault):
    """An outside note whose refusal differs from a missing one's, so a view caller learns that it exists."""
    _declare(vault)
    missing = "Knowledge Base/Notes/Patterns/no-such-note.md"
    before = {path: path.read_bytes() for path in _notes(vault)}
    hash_of_outside = __import__("hashlib").sha256((vault / OUTSIDE).read_bytes()).hexdigest()

    async def scenario(call):
        replies = {}
        for target in (OUTSIDE, missing):
            replies[target] = [
                (await call("notes.read", {"path": target}))[0],
                (await call("notes.set_status", {"path": target, "expected_hash": hash_of_outside,
                                                 "status": "draft", "why": "Park it."}))[0],
                (await call("notes.supersede", {"path": target, "expected_hash": hash_of_outside,
                                                "note_type": "insight", "title": "Breaker revisited",
                                                "text": TEXT, "validate_only": True}))[0],
            ]
        return replies

    replies = _serve(scenario)
    for outside, absent in zip(replies[OUTSIDE], replies[missing], strict=True):
        _missing_alike(outside, absent, OUTSIDE, missing)
    assert {path: path.read_bytes() for path in _notes(vault)} == before


def test_a_keyed_resend_under_the_view_replays_nothing_about_an_outside_note(vault):
    """A key replay that returns the first, viewless result about a note that the view withholds."""
    _declare(vault)
    missing = "Knowledge Base/Notes/Patterns/no-such-note.md"
    hash_before = __import__("hashlib").sha256((vault / OUTSIDE).read_bytes()).hexdigest()

    async def scenario(call):
        arguments = {"path": OUTSIDE, "expected_hash": hash_before, "status": "draft", "why": "Park it."}
        first, _ = await call("notes.set_status", arguments, view=None, key="k-status")
        again, meta = await call("notes.set_status", arguments, key="k-status")
        absent, _ = await call("notes.set_status", {**arguments, "path": missing}, key="k-missing")
        _, created = await _guarded_create(call, "Harbour tide drift", tags=[OFF_VIEW], view=None, key="k-create")
        # The resend carries the committed draft and its key, now under the view.
        return first, again, meta, absent, created

    first, again, meta, absent, (created, _) = _serve(scenario)
    assert first["status"] == "draft", first
    _missing_alike(again, absent, OUTSIDE, missing)
    assert first["content_hash"] not in json.dumps(again) and read_view.META_KEY not in meta
    assert created["already_committed"] is False, created


def test_a_keyed_create_resent_under_the_view_refuses_as_an_unavailable_target(vault):
    """A create replay under a view that returns the path, ref and hash of a note outside the view."""
    _declare(vault)

    async def scenario(call):
        arguments = {"title": "Harbour tide drift", "text": TEXT, "tags": [OFF_VIEW]}
        preview, _ = await call("notes.create", {**arguments, "validate_only": True}, view=None)
        commit = {**arguments, **{name: preview[name] for name in ("draft_id", "draft_hash", "draft_token")},
                  "relation_disposition": "reviewed_none", "relation_review_hash": preview["relation_review_hash"],
                  "relation_review_reason": REVIEW_REASON}
        first, _ = await call("notes.create", commit, view=None, key="k-create")
        return first, *(await call("notes.create", commit, key="k-create"))

    first, again, meta = _serve(scenario)
    assert first["already_committed"] is False, first
    assert _code(again) == "WRITE_REFUSED", again
    assert first["path"] not in json.dumps(again) and first["content_hash"] not in json.dumps(again)
    assert read_view.META_KEY not in meta


def _replays(first: dict, again: dict) -> None:
    assert again.get("already_committed") is True, again
    assert {name: again[name] for name in ("path", "ref", "content_hash")} == {
        name: first[name] for name in ("path", "ref", "content_hash")}, (first, again)


def test_a_create_or_supersede_committed_under_the_view_replays_when_resent_under_it(vault):
    """A resend under the view that refuses the caller's own committed draft, because the view hid its receipt."""
    _declare(vault)

    async def scenario(call):
        preview, (created, _) = await _guarded_create(call, "Harbour tide shift", key="c1")
        commit = _commit_of({"title": "Harbour tide shift", "text": TEXT}, preview)
        by_key, meta = await call("notes.create", commit, key="c2")
        unkeyed, _ = await call("notes.create", commit)
        replacement, (superseded, _) = await _guarded_supersede(call, created["path"], "Harbour tide shift revisited",
                                                                key="s1")
        resupersede, _ = await call("notes.supersede", replacement, key="s2")
        return commit, created, by_key, meta, unkeyed, replacement, superseded, resupersede

    commit, created, by_key, meta, unkeyed, replacement, superseded, resupersede = _serve(scenario)
    assert created["already_committed"] is False, created
    _replays(created, by_key)
    _replays(created, unkeyed)
    assert meta.get(read_view.META_KEY) == VIEW
    assert superseded["already_committed"] is False, superseded
    _replays(superseded, resupersede)
    # The replies that a writer which kept only its receipt rebuilds read the receipt under the view too.
    with principal.request_scope(principal.owner_principal(surface="mcp").with_read_view(VIEW)):
        _replays(created, guarded_notes.recover_create_reply(vault, commit))
        _replays(superseded, guarded_notes.recover_supersede_reply(vault, replacement))


def test_a_keyed_supersede_resent_under_the_view_refuses_for_a_successor_outside_it(vault):
    """A supersede key replay under the view that answers for a successor the view does not hold: one an editor
    tagged out of the view after the commit, or one that a commit without the view placed outside it."""
    _declare(vault)

    async def scenario(call):
        _, (created, _) = await _guarded_create(call, "Harbour tide shift")
        moved, (moved_away, _) = await _guarded_supersede(call, created["path"], "Harbour tide moved", key="s1")
        _tag(vault / moved_away["path"], OFF_VIEW)
        after_edit = await call("notes.supersede", moved, key="s1")
        outside, (placed, _) = await _guarded_supersede(call, INSIDE, "Rank fusion aside", tags=[OFF_VIEW],
                                                        view=None, key="k1")
        under_view = await call("notes.supersede", outside, key="k1")
        return moved_away, after_edit, placed, under_view

    moved_away, (after_edit, edit_meta), placed, (under_view, view_meta) = _serve(scenario)
    for first, again, meta in ((moved_away, after_edit, edit_meta), (placed, under_view, view_meta)):
        assert first["already_committed"] is False, first
        assert _code(again) == "WRITE_REFUSED", again
        assert first["path"] not in json.dumps(again) and first["content_hash"] not in json.dumps(again)
        assert read_view.META_KEY not in meta


def _forged(token: str, destination: str) -> str:
    """A draft token re-encoded by hand to name `destination`: the token is not signed."""
    from dataclasses import replace

    return replace(semantic_writes.DraftToken.decode(token), destination=destination).encode()


def test_a_draft_token_naming_an_outside_page_answers_as_one_naming_a_missing_page(vault):
    """A hand-made draft token whose commit refuses an outside page differently from a missing one, so a view
    caller learns which paths hold a page."""
    _declare(vault)
    aside = "Knowledge Base/Notes/Insights/harbour-tide-aside.md"
    (vault / aside).write_text(f"---\ntype: insight\ntags: [{OFF_VIEW}]\n---\n\n# Harbour tide aside\n\nAn aside.\n",
                               encoding="utf-8")
    pairs = ((aside, "Knowledge Base/Notes/Insights/no-such-note.md"),
             (OUTSIDE, "Knowledge Base/Notes/Patterns/no-such-note.md"))
    before = {path: path.read_bytes() for path in _notes(vault)}

    async def scenario(call):
        arguments = {"title": "Harbour tide shift", "text": TEXT}
        preview, _ = await call("notes.create", {**arguments, "validate_only": True})
        commit = _commit_of(arguments, preview)
        return [[(await call("notes.create", {**commit, "draft_token": _forged(commit["draft_token"], path)}))[0]
                 for path in pair] for pair in pairs]

    for (outside, missing), (outside_path, missing_path) in zip(_serve(scenario), pairs, strict=True):
        _missing_alike(outside, missing, outside_path, missing_path)
    assert {path: path.read_bytes() for path in _notes(vault)} == before


def test_a_note_named_under_the_view_never_depends_on_an_outside_page(vault):
    """A name numbered around an outside page, or a refusal that names the numbered path, so a view caller learns
    that a page holds the name."""
    _declare(vault)
    aside = "Knowledge Base/Notes/Insights/harbour-tide-aside.md"
    (vault / aside).write_text(f"---\ntype: insight\ntags: [{OFF_VIEW}]\n---\n\n# Harbour tide aside\n\nAn aside.\n",
                               encoding="utf-8")
    taken_pattern = OUTSIDE.rsplit("/", 1)[1].removesuffix(".md")

    async def scenario(call):
        replies = {}
        for slug in ("harbour-tide-aside", "harbour-tide-free"):
            replies[slug] = (await call("notes.create", {"title": "Harbour tide shift", "text": TEXT, "slug": slug,
                                                         "validate_only": True}))[0]
        for slug in (taken_pattern, "no-such-pattern"):
            replies[slug] = (await call("notes.create", {"title": "Circuit breaker", "text": TEXT, "slug": slug,
                                                         "note_type": "pattern", "validate_only": True}))[0]
        return replies

    replies = _serve(scenario)
    for slug in ("harbour-tide-aside", "harbour-tide-free"):
        tag = read_view.name_tag(replies[slug]["draft_id"])
        assert replies[slug]["path"] == f"Knowledge Base/Notes/Insights/{slug}{tag}.md", replies[slug]
    assert _code(replies[taken_pattern]) == "READ_VIEW_WRITE_OUTSIDE", replies[taken_pattern]
    assert replies[taken_pattern] == replies["no-such-pattern"]


#: A compiled note type and a lifecycle status that only the vault's registries declare.
VAULT_TYPE = "harbour-position"
VAULT_STATUS = "bench-checked"
_TYPED_SCOPE = json.dumps({
    "governance_version": 1, "id": MEMORY_SCOPE, "name": "Owner memory", "types": [VAULT_TYPE],
    "serves_view": VIEW, "exclude": {"paths": ["_Schema/**"]},
})


async def _save_registry(call, subject: str, upsert: dict) -> None:
    inspected, _ = await call("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": subject}},
                              view=None)
    saved, _ = await call("manage_memory", {"operation": "schema.save", "arguments": {
        "subject": subject, "expected_hash": inspected["content_hash"], "proposal": {"upsert": upsert},
        "why": "Declare a synthetic vocabulary entry."}}, view=None)
    assert "error" not in saved, saved


def test_a_view_writes_and_reads_with_the_vault_registries(vault):
    """Registry admission that applies the view, which its caller can always omit: a vault type then reads as
    unsupported and a vault status as unclassified under the view, while the same owner uses both without it."""

    async def scenario(call):
        await _save_registry(call, "note-types", {VAULT_TYPE: {
            "label": "Harbour position", "description": "A synthetic position note.",
            "attributes": {"role": "compiled", "folder": "Notes/Harbour Positions"}}})
        await _save_registry(call, "statuses", {VAULT_STATUS: {"attributes": {"class": "pending"}}})
        assert _govern(vault, {"scopes/owner-memory.yaml": _TYPED_SCOPE})["status"] == "committed"
        arguments = {"title": "Harbour tide position", "note_type": VAULT_TYPE, "text": TEXT}
        preview, _ = await call("notes.create", {**arguments, "validate_only": True})
        assert "draft_token" in preview, preview
        created, _ = await call("notes.create", _commit_of(arguments, preview))
        page = vault / created["path"]
        # An editor sets the vault status outside every write door.
        page.write_text(page.read_text(encoding="utf-8").replace("\nstatus: active\n", f"\nstatus: {VAULT_STATUS}\n", 1),
                        encoding="utf-8")
        read, _ = await call("notes.read", {"path": created["path"]})
        changed, _ = await call("notes.set_status", {"path": created["path"], "status": "draft",
                                                     "expected_hash": read.get("content_hash"), "why": "Park it."})
        shipped, _ = await call("notes.create", {"title": "Harbour tide insight", "note_type": "insight", "text": TEXT,
                                                 "validate_only": True})
        return created, read, changed, shipped

    created, read, changed, shipped = _serve(scenario)
    assert created["path"].startswith("Knowledge Base/Notes/Harbour Positions/"), created
    assert (read["status"], read["status_class"]) == (VAULT_STATUS, "pending"), read
    assert changed["status"] == "draft", changed
    # The view still narrows: a shipped type that its scope does not select stays outside it.
    assert _code(shipped) == "READ_VIEW_WRITE_OUTSIDE", shipped


def test_a_view_create_commits_a_vault_type_under_activated_vocabulary_authority(activated_vault):
    """A publication witness that admits the registry against the view after its reader admitted it without the
    view, so a view create of a vault type previews and then fails at commit."""
    from evermatter import note_types

    vault = activated_vault
    _declare(vault, ("Notes/Harbour Positions/**",))
    overlay = note_types.SPEC.overlay(vault)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        f"schema_version: 1\nentries:\n  {VAULT_TYPE}:\n    label: Harbour position\n"
        "    description: A synthetic position note.\n"
        "    attributes: {role: compiled, folder: Notes/Harbour Positions}\n", encoding="utf-8")
    arguments = {"title": "Harbour tide position", "note_type": VAULT_TYPE, "text": TEXT}
    with principal.request_scope(principal.owner_principal(surface="mcp").with_read_view(VIEW)):
        preview = guarded_notes.op_create_guarded_note(activated_vault, **arguments, validate_only=True)
        assert "draft_token" in preview, preview
        created = guarded_notes.op_create_guarded_note(activated_vault, **_commit_of(arguments, preview))
    assert created["path"].startswith("Knowledge Base/Notes/Harbour Positions/"), created



def test_a_search_under_the_view_returns_the_statements_of_inside_pages_only(vault, warm_managed_cell):
    """A statement's own address was judged as a file path, which no scope holds, so every statement hit was lost and
    the first line of the answer still counted it."""
    pages = {"Knowledge Base/Notes/Insights/harbour-tides.md": "1" * 32,
             "Knowledge Base/Notes/Patterns/harbour-tides-outside.md": "2" * 32}
    for path, identity in pages.items():
        page = vault / path
        page.write_text(
            f"---\ntype: {'insight' if 'Insights' in path else 'pattern'}\ntitle: {page.stem}\nstatus: active\n"
            f"exomem_id: {identity[:8]}-{identity[:4]}-4{identity[:3]}-8{identity[:3]}-{identity[:12]}\n---\n\n# {page.stem}\n\n{TEXT}"
            + ("" if "Insights" in path else "\n- [finding] The zebra crossing floods at noon.\n"), encoding="utf-8")
    _declare(vault)
    warm_managed_cell(vault)

    async def scenario(call):
        return [(await call("search_memory", {
            "query": query, "detail": "full", "options": {"categories": ["finding"]}}, view=view))[0]
            for query, view in (("harbour tide table shifts", None), ("harbour tide table shifts", VIEW),
                                ("zebra crossing floods", None), ("zebra crossing floods", VIEW))]

    full, viewed, elsewhere, nothing = _serve(scenario)
    inside, outside = pages
    assert [hit["parent_path"] for hit in full["hits"]] == [inside, outside]
    # The same hit, ranked as if the outside page were absent, and a first line that counts what it returns.
    assert [{**hit, "signals": None} for hit in viewed["hits"]] == [{**full["hits"][0], "signals": None}]
    assert viewed["user_summary"] == "Found 1 match."
    assert "outside" not in json.dumps(viewed) and "22222222" not in json.dumps(viewed)
    assert outside in {hit["parent_path"] for hit in elsewhere["hits"]}
    assert (nothing["hits"], nothing["user_summary"]) == ([], "Found no matches.")


@pytest.mark.parametrize(("identity", "name"), [
    ("no-id", "harbour-tides"), ("shared-id", "harbour-tides"), ("no-id", "harbour#1-tides"), ("no-id", "harbour#1#2-tides")])
def test_a_statement_hit_stays_whether_or_not_a_withheld_page_shares_its_address(vault, warm_managed_cell, identity, name):
    """The address of a statement on a page with no id is a path, and one id can stand in two pages. The release check
    dropped both hits after the search had counted them, and the second only while the outside page was there. The name of
    a page can hold the sign that starts the statement's part of the address, and the outside page the name before it."""
    _declare(vault)
    scope = vault / SCOPES / "memory.yaml"
    scope.write_text(scope.read_text(encoding="utf-8").replace(
        'paths: ["Notes/Insights/**"]', "tags: [harbour]"), encoding="utf-8")
    held = "" if identity == "no-id" else "exomem_id: 33333333-3333-4333-8333-333333333333\n"
    inside = f"Knowledge Base/Notes/Insights/{name}.md"
    outside = (f"Knowledge Base/Notes/Insights/{name.partition('#')[0]}.md" if "#" in name
               else "Knowledge Base/Notes/Patterns/harbour-tides-outside.md")
    for path, kind, tag in ((inside, "insight", "harbour"), (outside, "pattern", "quarry")):
        (vault / path).write_text(
            f"---\ntype: {kind}\ntitle: {Path(path).stem}\nstatus: active\ntags: [{tag}]\n{held}---\n\n"
            f"# {Path(path).stem}\n\n{TEXT}", encoding="utf-8")
    find = {"query": "harbour tide table shifts", "detail": "full", "options": {"categories": ["finding"]}}

    def viewed() -> dict:
        warm_managed_cell(vault)

        async def scenario(call):
            return (await call("search_memory", find))[0]

        return _serve(scenario)

    beside = viewed()
    (vault / outside).unlink()
    alone = viewed()
    assert [hit["parent_path"] for hit in beside["hits"]] == [inside]
    assert beside["user_summary"] == "Found 1 match."
    # A score can still differ, because the index counts every page; the answer names nothing of the outside page.
    for reply in (beside, alone):
        for hit in reply["hits"]:
            hit.pop("signals", None)
    assert beside == alone


def test_the_first_line_of_a_search_counts_the_hits_that_the_release_check_leaves(vault):
    """The count was taken first, so a hit that the check then dropped told the caller that something is withheld."""
    _declare(vault)
    found = {"hits": [{"path": INSIDE}, {"path": OUTSIDE}]}
    owner = principal.owner_principal(surface="mcp")
    for who, count in ((owner, "2 matches"), (owner.with_read_view(VIEW), "1 match")):
        with principal.request_scope(who):
            reply = egress.postfilter(
                "ask_memory", commands._agent_search_reply(found, internals=False, vault_root=vault), vault)
        assert (len(reply["hits"]), reply["user_summary"]) == (int(count[0]), f"Found {count}.")


#: The fields of a search reply that count, name or continue past what the reply shows.
BEYOND_THE_HITS = {
    "total", "total_exact", "offset", "tiers", "list_changed", "more_may_match", "continuation", "near_categories",
    "categories_in_use", "categories_beyond_pool", "categories_not_counted",
}


def test_no_count_or_list_of_a_search_tells_the_view_of_a_withheld_match(vault, warm_managed_cell):
    """A complete list says its total, a cut page that more may match, a short one the categories near it. Each is
    counted over whole-vault rows, so a caller with a view gets none, and the same answer without the withheld page."""
    _declare(vault)
    withheld = "Knowledge Base/Notes/Patterns/harbour-tides-outside.md"
    for path, identity, lines in (
        ("Knowledge Base/Notes/Insights/harbour-tides.md", "1" * 12, ("tidefact] The harbour tide shifts in spring.",)),
        (withheld, "2" * 12, (
            "tidefact] The harbour tide floods the pier.", "tidefacts] The harbour tide turns at noon.")),
    ):
        (vault / path).write_text(
            f"---\ntype: {'insight' if 'Insights' in path else 'pattern'}\ntitle: {Path(path).stem}\nstatus: active\n"
            f"exomem_id: 11111111-1111-4111-8111-{identity}\n---\n\n# {Path(path).stem}\n\n## Observations\n\n"
            + "".join(f"- [{line}\n" for line in lines), encoding="utf-8")
    exact = {"query": "", "limit": 1, "options": {"categories": ["tidefact"]}}
    searches = {
        "exact": exact,
        "widened": {**exact, "options": {**exact["options"], "widen_categories": True}},
        "ranked": {"query": "harbour tide", "limit": 1, "options": {"categories": ["tidefact"]}},
        "list": {"query": "", "options": {"list_categories": True}},
        "named list": {"query": "", "options": {"list_categories": True, "categories": ["tidefact"]}},
        "near": {**exact, "limit": 5},
    }

    def ask(view: str | None, more: str | None = None) -> dict[str, dict]:
        warm_managed_cell(vault)

        async def scenario(call):
            asked = searches | ({"next page": {**exact, "more": more}} if more else {})
            return {name: (await call("search_memory", arguments, view=view))[0] for name, arguments in asked.items()}

        return _serve(scenario)

    owner = ask(None)
    # The withheld page moves every one of these answers for the owner, so its absence below proves something.
    assert owner["exact"]["total"] == 2 and owner["widened"]["total"] == 2, owner
    assert owner["ranked"]["more_may_match"] is True
    assert "tidefacts" in json.dumps(owner["list"]) and "tidefact (2)" in owner["named list"]["user_summary"]
    assert "tidefacts" in json.dumps(owner["near"]["near_categories"])

    beside = ask(VIEW, owner["exact"]["continuation"])
    (vault / withheld).unlink()
    alone = ask(VIEW, owner["exact"]["continuation"])

    for name, reply in beside.items():
        assert BEYOND_THE_HITS.isdisjoint(reply), (name, reply)
        told = json.dumps(reply)
        assert "tidefacts" not in told and "222222222222" not in told and "outside" not in told, (name, reply)
    for name in ("exact", "ranked", "near"):
        assert len(beside[name]["hits"]) == 1 and beside[name]["user_summary"].startswith("Found 1 match."), beside[name]
    assert "error" in beside["next page"]
    # A score can still differ, because the index counts every page.
    for reply in (*beside.values(), *alone.values()):
        for hit in reply.get("hits", ()):
            hit.pop("signals", None)
    assert beside == alone


def _owner_counts(vault, **arguments) -> dict[str, dict]:
    """What an owner's list of statements and list of categories say, through the command that serves both."""
    ask = next(command for command in commands.PRODUCT_COMMANDS if command.name == "ask_memory")
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        return {name: writer_lease.invoke_command(ask, vault, query="", **searched, **arguments) for name, searched in (
            ("matches", {"categories": ["tidefact"], "limit": 5}), ("categories", {"list_categories": True}))}


def _tide_pages(vault: Path) -> None:
    for folder, kind, identity, lines in (
        ("Insights", "insight", "1" * 12, "- [tidefact] The harbour tide shifts in spring.\n"),
        ("Patterns", "pattern", "2" * 12,
         "- [tidefact] The harbour tide floods the pier.\n- [tidefacts] The harbour tide turns at noon.\n")):
        (vault / f"Knowledge Base/Notes/{folder}/harbour-tides-{folder.lower()}.md").write_text(
            f"---\ntype: {kind}\ntitle: harbour tides {folder}\nstatus: active\n"
            f"exomem_id: 11111111-1111-4111-8111-{identity}\n---\n\n# harbour tides {folder}\n\n## Observations\n\n{lines}",
            encoding="utf-8")


def test_a_policy_that_does_not_compile_leaves_the_owner_no_counts(vault, warm_managed_cell):
    """Such a policy withholds every page, and the counts still named the categories of all of them."""
    _tide_pages(vault)
    warm_managed_cell(vault)
    assert "tidefacts" in json.dumps(_owner_counts(vault))
    _declare(vault, scope_id="no scope id")
    warm_managed_cell(vault)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        assert policy.load(vault).blocked

    replies = _owner_counts(vault)

    assert replies["matches"]["total"] == 0 and not replies["matches"]["hits"]
    assert "near_categories" not in replies["matches"] and not replies["categories"].get("categories_in_use")
    assert "tidefacts" not in json.dumps(replies)


@pytest.mark.parametrize("order", [(None, "marketing"), ("marketing", None)])
def test_the_counts_of_a_repeated_search_follow_its_declared_purpose(order, vault, warm_managed_cell):
    """A rule can withhold a page for one purpose only. The kept answer of the search without it was served again."""
    from test_governance_egress import write_rule, write_scope

    write_scope(vault)
    write_rule(vault, ceiling=egress.LEVEL_NONE, audience="owner",
               extra="purpose: marketing\npurpose_condition: matches\n")
    _tide_pages(vault)
    warm_managed_cell(vault)
    for purpose in order:
        replies = _owner_counts(vault, **({"purpose": purpose} if purpose else {}))
        shown = 1 if purpose else 2
        assert (len(replies["matches"]["hits"]), replies["matches"]["total"]) == (shown, shown), purpose
        assert ("tidefacts" in json.dumps(replies["matches"])) is (purpose is None), purpose
        assert f"tidefact ({shown})" in replies["categories"]["user_summary"], purpose
        assert ("tidefacts" in json.dumps(replies["categories"])) is (purpose is None), purpose


def test_a_page_with_a_number_sign_in_its_name_is_no_statement_of_another_page(vault):
    """The part before the sign can name an open page. The whole name is a page of its own, so its own text decides."""
    _declare(vault)
    scope = vault / SCOPES / "memory.yaml"
    scope.write_text(scope.read_text(encoding="utf-8").replace(
        'paths: ["Notes/Insights/**"]', "tags: [harbour]"), encoding="utf-8")
    inside = "Knowledge Base/Notes/Insights/harbour-tides.md"
    outside = f"{inside}#draft.md"
    for path, tag in ((inside, "harbour"), (outside, "quarry")):
        (vault / path).write_text(
            f"---\ntype: insight\ntitle: Tides\nstatus: active\ntags: [{tag}]\n---\n\n# Tides\n\n{TEXT}", encoding="utf-8")
    statement = f"{inside}#crew"
    with principal.request_scope(principal.owner_principal(surface="mcp").with_read_view(VIEW)):
        reply = egress.postfilter(
            "ask_memory", {"hits": [{"path": path} for path in (inside, outside, statement)]}, vault)
    assert [hit["path"] for hit in reply["hits"]] == [inside, statement]


def test_the_addresses_of_one_reply_are_looked_up_together(vault, monkeypatch):
    """Each lookup of an id can read every page of the vault, so a lookup for each hit grows with the hits."""
    from evermatter import memory_refs

    _declare(vault)
    ids = [f"{number:08d}-1111-4111-8111-111111111111" for number in range(12)]
    for number, identity in enumerate(ids):
        (vault / f"Knowledge Base/Notes/Insights/tide-{number}.md").write_text(
            f"---\ntype: insight\nstatus: active\nexomem_id: {identity}\n---\n\n# Tide {number}\n\n{TEXT}", encoding="utf-8")
    lookups = []
    find = memory_refs.paths_for_ids_read_only
    monkeypatch.setattr(memory_refs, "paths_for_ids_read_only",
                        lambda root, asked, **options: lookups.append(set(asked)) or find(root, asked, **options))
    counts = {}
    for size in (2, 12):
        hits = [{"path": f"Knowledge Base/Notes/Insights/tide-{number}.md",
                 "unit_ref": f"{memory_refs.memory_ref(ids[number])}#crew"} for number in range(size)]
        with principal.request_scope(principal.owner_principal(surface="mcp").with_read_view(VIEW)):
            reply = egress.postfilter("ask_memory", {"hits": hits}, vault)
        assert len(reply["hits"]) == size
        counts[size] = len(lookups)
        lookups.clear()
    assert counts[2] == counts[12] == 1, counts
