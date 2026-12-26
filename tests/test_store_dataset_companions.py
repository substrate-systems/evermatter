"""A store request may share discovery, but a new read must see every current dataset claim."""

from __future__ import annotations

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

from evermatter import commands, held_fs, published_admission, schema, state_paths, writer_lease
from evermatter.governance import companions, egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read

DATA = "Knowledge Base/Notes/Tides.csv"
CARD = "Knowledge Base/Notes/Tides.md"


def _card(root: Path) -> bytes:
    data = b"station,measure\nbeacon,high\n"
    (root / DATA).write_bytes(data)
    descriptor = _bound_descriptor(DATA, data, artifact_class="dataset", format="csv")
    fields = dict(type="dataset", data_file=DATA, format="csv", governance_companion=descriptor)
    return f"---\n{yaml.safe_dump(fields)}---\n".encode()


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
