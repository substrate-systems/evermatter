"""A store request may share discovery, but a new read must see every current dataset claim."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from test_activation_request_path_no_sweep import _FilesystemCalls
from test_governance_membership import _bound_descriptor
from test_vault_store_read_write import writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_served import (  # noqa: F401
    ALPHA,
    call,
    coordinator_url,
    stored,
    store_thread,
    vault,
)
from test_vault_store_served import commit as served_commit

from evermatter import commands, held_fs, published_admission, schema, state_paths, writer_lease
from evermatter.governance import companions, connector_boundary, egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read, write

DATA = "Knowledge Base/Notes/Tides.csv"
CARD = "Knowledge Base/Notes/Tides.md"


def _card(root: Path) -> bytes:
    data = b"station,measure\nbeacon,high\n"
    (root / DATA).write_bytes(data)
    descriptor = _bound_descriptor(DATA, data, artifact_class="dataset", format="csv")
    fields = dict(type="dataset", data_file=DATA, format="csv", governance_companion=descriptor)
    return f"---\n{yaml.safe_dump(fields)}---\n".encode()


def _connector(kb, tmp_path, monkeypatch, selector):
    scope = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
    (kb / "_Governance/scopes/tides.yaml").write_text(
        f"governance_version: 1\nid: {scope}\nname: Tides\n{selector}\n")
    config = tmp_path / "boundary.json"

    def deny(*ids):
        config.write_text(json.dumps({
            "version": 1, "clients": [],
            "default_denied_scope_ids": ["01ARZ3NDEKTSV4RRFFQ69G5FAV", *ids],
        }))

    deny()
    monkeypatch.setenv(connector_boundary.CONFIG_ENV, str(config))
    return lambda: deny(scope)


@pytest.mark.parametrize(("tool", "options", "change"), [
    ("read_memory", {}, "exclude"),
    ("read_memory", {"include_history": True}, "exclude"),
    ("read_memory", {"unit_ref": "evermatter://memory/12345678-1234-5678-1234-567812345678#tide"}, "exclude"),
    ("fetch", {}, "exclude"),
    ("read_memory", {}, "ceiling"),
    ("query_dataset", {}, "exclude"),
    ("query_dataset", {}, "exclude_card"),
    ("query_dataset", {}, "ceiling"),
    ("query_dataset", {}, "claim"),
    ("query_dataset", {"aggregate": "profile"}, "claim"),
    ("query_dataset", {"aggregate": "count"}, "claim"),
])
def test_direct_release_uses_current_rules_and_claims(stored, tmp_path, monkeypatch, tool, options, change):  # noqa: F811
    restrict_external(stored, 'tags: ["private"]')
    kb = stored / "Knowledge Base"
    extra = kb / ".incoming" / "Second.md"
    extra.parent.mkdir()
    card = _card(stored)
    page = (b"---\ntype: insight\ntitle: Alpha\ntags: [confidential]\n"
            b"exomem_id: 12345678-1234-5678-1234-567812345678\n---\n- [fact] High tide ^tide\n")
    if change == "ceiling":
        narrow = _connector(kb, tmp_path, monkeypatch, "tags: [confidential]")
    dataset = tool == "query_dataset"
    path = DATA if dataset else ALPHA
    gate = "annotate_dataset" if dataset else "annotate_page"
    original = getattr(egress, gate)
    visits = 0
    # Compiled history reads the parent again to bind its current identity.
    final = 2 if options.get("include_history") else 1

    def close(*args, **kwargs):
        nonlocal visits
        visits += 1
        if visits != final:
            return original(*args, **kwargs)
        # Fetch can reach this point without any earlier host check. Exercise a warm policy too.
        assert egress.content_permits(stored, path, EXTERNAL)
        if change == "claim":
            extra.write_bytes(card)
        elif change == "ceiling":
            narrow()
        else:
            target = CARD if change == "exclude_card" else path
            (kb / "_access.yaml").write_text(f"excluded: [{target.removeprefix('Knowledge Base/')}]\n")
        return original(*args, **kwargs)

    tools = commands.COMMANDS if tool == "fetch" else commands.product_commands_for("mcp")
    command = next(c for c in tools if c.name == tool)
    injected = (stored, schema.load_source_schema(stored)) if command.needs_schema else (stored,)
    arguments = {"id" if tool == "fetch" else "path": path, **options}
    with store_thread(stored), request_scope(EXTERNAL):
        served_commit(stored, puts=(write.PagePut(CARD, card), write.PagePut(ALPHA, page)))
        allowed = writer_lease.invoke_command(command, *injected, **arguments)
        assert allowed
        if "unit_ref" in options:
            assert allowed["status"] == "found"
        monkeypatch.setattr(egress, gate, close)
        with pytest.raises(ValueError, match="^NOT_FOUND:"):
            writer_lease.invoke_command(command, *injected, **arguments)
        assert visits == final


@pytest.mark.parametrize("gate", ["release_allows_frames", "release_allows_download"])
def test_binary_release_rechecks_the_connector(vault, tmp_path, monkeypatch, gate):  # noqa: F811
    path = "Knowledge Base/Notes/Film.mp4"
    (vault / path).write_bytes(b"clip")
    # A path selector needs no descriptor, so the only change is the connector's ceiling.
    restrict_external(vault, 'paths: ["Knowledge Base/Notes/Private.md"]')
    narrow = _connector(vault / "Knowledge Base", tmp_path, monkeypatch, f'paths: ["{path}"]')
    release = getattr(egress, gate)
    with request_scope(EXTERNAL), state_paths.resolution_scope():
        assert egress.content_permits(vault, path, EXTERNAL)
        assert release(vault, path)
        narrow()
        assert not release(vault, path)
        if gate == "release_allows_frames":
            for media in ("video", "audio"):
                with pytest.raises(ValueError, match="^NOT_FOUND:"):
                    commands.op_read_media(vault, path=path, media=media)


def test_reuse_never_opens_a_dataset_on_incomplete_claims(stored, writer):  # noqa: F811
    card = _card(stored)
    folder = stored / "Knowledge Base/.incoming"
    folder.mkdir()
    extra = folder / "Second.md"
    commit(writer, {CARD: card})
    with read.request_snapshot(stored), published_admission.deciding():
        original = companions.classify(stored, DATA)
        assert companions.classify(stored, DATA) == original
        extra.write_bytes(card)
        with pytest.raises(companions.CompanionClassificationError) as changed:
            companions.classify(stored, DATA)
        assert changed.value.reason == "companion_ambiguous"
    with read.request_snapshot(stored), published_admission.deciding():
        for _ in range(2):
            with pytest.raises(companions.CompanionClassificationError) as duplicate:
                companions.classify(stored, DATA)
            assert duplicate.value.reason == "companion_ambiguous"
        # A failed reopen cannot make the stored claim the only one.
        extra.unlink()
        with pytest.raises(companions.CompanionClassificationError) as lost:
            companions.classify(stored, DATA)
        assert lost.value.reason == "companion_unsafe"


def test_reuse_never_opens_a_dataset_after_a_folder_closes(stored, writer, monkeypatch):  # noqa: F811
    commit(writer, {CARD: _card(stored)})
    folder = "Knowledge Base/.incoming"
    (stored / folder).mkdir()
    with held_fs.acquire(stored).require() as fs, fs.parent(folder).require() as held:
        identity = held.identity
        backend = type(fs)
    children = backend.children

    def refuse(fs, parent, **kwargs):
        if parent.identity == identity:
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "cannot list folder"))
        return children(fs, parent, **kwargs)

    with read.request_snapshot(stored), published_admission.deciding():
        companions.classify(stored, DATA)
        monkeypatch.setattr(backend, "children", refuse)
        with pytest.raises(companions.CompanionClassificationError) as closed:
            companions.classify(stored, DATA)
        assert closed.value.reason == "companion_unsafe"


def test_assignment_cannot_release_on_a_cached_missing_claim(stored, monkeypatch):  # noqa: F811
    from evermatter.governance import membership, policy
    from evermatter.vocabulary import instances

    restrict_external(stored, 'tags: ["private"]')
    rules = policy.load(stored)
    card = _card(stored)
    folder = stored / "Knowledge Base/.incoming"
    folder.mkdir()
    monkeypatch.setattr(instances, "bound_scopes", lambda root, path, compiled: frozenset())
    with read.request_snapshot(stored), published_admission.deciding():
        assert membership.evaluate_path_only(stored, DATA, rules).state == "classified"
        (folder / "New.md").write_bytes(card.replace(b"confidential", b"private"))
        assert membership.evaluate_path_only(stored, DATA, rules).scope_ids == frozenset(rules.scopes)


def test_disk_and_store_claims_and_access_are_current_on_each_read(stored, writer, monkeypatch):  # noqa: F811
    restrict_external(stored, 'tags: ["private"]')
    card = _card(stored)
    outside = stored / "Knowledge Base/.incoming"
    outside.mkdir()
    extra = outside / "Report.MD"

    def visible():
        with request_scope(EXTERNAL), read.request_snapshot(stored), published_admission.deciding():
            return egress.annotate_dataset(stored, {"path": DATA}, representation="rows") is not None

    assert not visible()
    extra.write_bytes(card)
    assert visible()
    with read.request_snapshot(stored), published_admission.deciding():
        original = companions.classify(stored, DATA)
        assert companions.classify(stored, DATA) == original
        extra.write_bytes(card + b"\nChanged\n")
        with pytest.raises(companions.CompanionClassificationError) as changed:
            companions.classify(stored, DATA)
        assert changed.value.reason == "companion_unsafe"
    renamed = extra.rename(extra.with_suffix(".txt"))
    assert not visible()
    extra.symlink_to(renamed)
    assert not visible()
    extra.unlink()
    elsewhere = stored.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "Report.md").write_bytes(card)
    link = outside / "linked"
    link.symlink_to(elsewhere, target_is_directory=True)
    assert not visible()
    link.unlink()
    commit(writer, {CARD: card})
    assert visible()
    with request_scope(EXTERNAL), read.request_snapshot(stored), published_admission.deciding():
        assert egress.annotate_dataset(stored, {"path": DATA}, representation="rows")
        # A second claim turns up between deciding the body and releasing it.
        extra.write_bytes(card)
        with published_admission.deciding(own=True):
            assert egress.annotate_dataset(stored, {"path": DATA}, representation="rows") is None
    assert not visible()
    with monkeypatch.context() as patch:
        # A full inventory must never turn a second claim into an omitted one.
        patch.setattr(companions, "_DISK_CARD_LIMIT", 0)
        with read.request_snapshot(stored), published_admission.deciding():
            for _ in range(2):
                with pytest.raises(companions.CompanionClassificationError) as ambiguous:
                    companions.classify(stored, DATA)
                assert ambiguous.value.reason == "companion_ambiguous"
    extra.unlink()
    assert visible()
    access = stored / "Knowledge Base/_access.yaml"
    access.write_text("excluded: [Notes/Tides.md]\n")
    assert not visible()
    access.write_text("excluded: []\n")
    assert visible()
    commit(writer, {CARD: card.replace(b"confidential", b"private")})
    assert not visible()
    commit(writer, {CARD: card})
    assert visible()
    commit(writer, {"Knowledge Base/Notes/Other.md": card})
    assert not visible()


def test_error_filter_rechecks_a_claim_added_after_the_body(stored):  # noqa: F811
    restrict_external(stored, 'tags: ["private"]')
    card = _card(stored)
    incoming = stored / "Knowledge Base/.incoming"
    incoming.mkdir()
    (incoming / "First.md").write_bytes(card)

    def fail(*args, **kwargs):
        assert egress.annotate_dataset(stored, {"path": DATA}, representation="rows")
        (incoming / "Second.md").write_bytes(card)
        raise ValueError(f"could not read {DATA}")

    command = next(c for c in commands.product_commands_for("mcp") if c.name == "read_memory")
    injected = (stored, schema.load_source_schema(stored)) if command.needs_schema else (stored,)
    with store_thread(stored), request_scope(EXTERNAL), pytest.raises(ValueError) as error:
        writer_lease.invoke_command(replace(command, leaf=fail), *injected, path=ALPHA)
    assert "Tides.csv" not in str(error.value)
    assert egress.UNAVAILABLE_REFERENCE in str(error.value)


def test_read_cost_does_not_repeat_the_walk_for_each_dataset(stored, monkeypatch):  # noqa: F811
    restrict_external(stored, 'tags: ["private"]')
    folder = stored / "Knowledge Base/.incoming"
    folder.mkdir()
    (folder / "Index.md").write_text("# Incoming\n")
    with held_fs.acquire(stored).require() as fs, fs.parent("Knowledge Base/.incoming").require() as held:
        identity = held.identity
        backend = type(fs)
    tools = {c.name: c for c in commands.product_commands_for("mcp")}
    source = schema.load_source_schema(stored)
    requests = {
        "read_memory": {"path": ALPHA},
        "ask_memory": {"query": "lighthouse keeper"},
        "activate_context": {"turn": "What does the lighthouse keeper log about the tide?"},
    }
    children = backend.children
    owner = threading.get_ident()
    counts = {}

    def listed(fs, parent, **kwargs):
        nonlocal visits
        if threading.get_ident() == owner and parent.identity == identity:
            visits += 1
        return children(fs, parent, **kwargs)

    page_read = tools["read_memory"]

    def read_page(*args, **kwargs):
        state_paths.vault_state_dir(stored)
        repeated = _FilesystemCalls(stored)
        with monkeypatch.context() as patch:
            repeated.install(patch)
            state_paths.vault_state_dir(stored)
        assert repeated.total == 0, repeated.report()
        return page_read.leaf(*args, **kwargs)

    tools["read_memory"] = replace(page_read, leaf=read_page)
    with store_thread(stored):
        for who in (owner_principal(surface="mcp"), EXTERNAL):
            for name, args in requests.items():
                command = tools[name]
                injected = (stored, source) if command.needs_schema else (stored,)
                with request_scope(who):
                    writer_lease.invoke_command(command, *injected, **args)
                for saved in (False, True):
                    if saved:
                        call(stored, "remember", title=f"Report {len(counts)}",
                             content="## Claim\n\nThe ferry left at dusk.\n",
                             relation_disposition="reviewed_none", relation_review_reason="Independent report.")
                    visits = 0
                    calls = _FilesystemCalls(stored)
                    with request_scope(who), monkeypatch.context() as patch:
                        calls.install(patch)
                        patch.setattr(backend, "children", listed)
                        reply = writer_lease.invoke_command(command, *injected, **args)
                    assert "error" not in reply
                    if name == "read_memory":
                        assert "lighthouse" in reply["body"]
                    elif name == "ask_memory":
                        assert reply["hits"]
                    else:
                        assert not reply["abstained"]
                    counts[who.audience_id, name, saved] = (calls.total, visits)
    # One held listing visits an unowned folder for its entries and for the projection check.
    assert any(visits for _, visits in counts.values()), counts
    assert all(calls and visits <= 2 for calls, visits in counts.values()), counts


def test_absolute_vault_placement_shares_a_resolution_with_both_spellings(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    root.mkdir()
    resolve = Path.resolve
    resolutions = []

    def counted(path, *args, **kwargs):
        if path == root:
            resolutions.append(path)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted)
    with state_paths.resolution_scope():
        assert state_paths.resolved_vault_path(root) == state_paths.resolved_vault_path(root, expanduser=False)
        state_paths.vault_state_dir(root)
    # Placement validation still resolves the vault independently.
    assert len(resolutions) == 2
