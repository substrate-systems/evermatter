"""What a store-mode write pays per page (OpenSpec make-vault-store-canonical, task 2.2).

A store-mode write runs with the store thread's writer bound, so every caller's release filter
decides each page, the owner's included. These tests hold the write to work that does not grow with
the vault: decisions that do not grow with the pages (a set is decided by scope class, each page that
the class route cannot prove stays per page); one policy load and one store snapshot per set of
decisions, whose vault store readers, path resolutions and SQL statements do not grow with the pages
decided; the corpus admission boundary records no receipt; and no registry re-derivation for a write
that changes no registry input.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import commands, entity_recurrence, semantic_contract
from evermatter import vault as vault_module
from evermatter.collection_store import connection, runtime
from evermatter.collection_store import governance as store_governance
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import egress, policy, receipts
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read, rederive, write

stored, writer, served = read_write.stored, read_write.writer, write_path.served


def grow(writer, start, count, *, on_disk=None):
    """Commit ``count`` pages: insight notes that link each other, and People entities.

    ``on_disk`` is a vault root that also holds each page as a file, as a vault that was a file vault does.
    """
    puts = []
    for number in range(start, start + count):
        if number % 4 == 0:
            rel = f"Knowledge Base/Entities/People/Person {number}.md"
            body = (
                f"---\ntitle: Person {number}\ntype: entity\nentity_type: person\n"
                f"status: active\n---\n# Person {number}\n\nA keeper of the tide ledger.\n"
            )
        else:
            rel = f"Knowledge Base/Notes/Note {number}.md"
            body = (
                f"---\ntitle: Note {number}\ntype: insight\nstatus: active\n---\n"
                f"# Note {number}\n\nThe tide rose, as [[Note {max(number - 1, 1)}]] records.\n"
            )
        puts.append(write.PagePut(rel, body.encode()))
        if on_disk is not None:
            (on_disk / rel).parent.mkdir(parents=True, exist_ok=True)
            (on_disk / rel).write_bytes(body.encode())
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "growth", puts=tuple(puts)))


class Counts:
    """How often a write decides a page, loads the policy, builds a store authorization, opens a
    store snapshot and builds the registry index; how often its decisions open a vault store reader
    and resolve a path; how many SQL statements its decision sweeps issue; and how many receipts its
    corpus admission boundary records."""

    NAMES = (
        "decisions", "loads", "authorizations", "snapshots", "readers", "realpaths", "indexes",
        "sweep_statements", "corpus_receipts",
    )
    #: The command name the corpus build gives the boundary that decides its pages.
    CORPUS_BOUNDARY = "semantic_corpus_admission"

    def __init__(self, monkeypatch, writer):
        self.seen = Counter()
        for name, owner, attribute in (
            ("loads", policy, "load"),
            ("authorizations", store_governance.OperationAuthorization, "__init__"),
            ("indexes", entity_recurrence, "registry_index"),
        ):
            monkeypatch.setattr(owner, attribute, self.counted(name, getattr(owner, attribute)))
        snapshot = CollectionWriter.read_snapshot

        def opened(writer, *args, **kwargs):
            # A snapshot nested in an open transaction joins it; only an outer one opens one.
            self.seen["snapshots"] += not writer.connection.in_transaction
            return snapshot(writer, *args, **kwargs)

        monkeypatch.setattr(CollectionWriter, "read_snapshot", opened)
        # Lease, freshness and warm-up work resolves paths and opens readers on its own schedule,
        # so only what a decision does counts.
        deciding, sweeping, decide = threading.local(), threading.local(), egress._decide_path

        def decided(*args, **kwargs):
            self.seen["decisions"] += 1
            deciding.depth = getattr(deciding, "depth", 0) + 1
            sweeping.depth = getattr(sweeping, "depth", 0) + 1
            try:
                return decide(*args, **kwargs)
            finally:
                deciding.depth -= 1
                sweeping.depth -= 1

        monkeypatch.setattr(egress, "_decide_path", decided)
        context = egress.release_decision_context

        @contextmanager
        def held(vault_root):
            sweeping.depth = getattr(sweeping, "depth", 0) + 1
            try:
                with context(vault_root):
                    yield
            finally:
                sweeping.depth -= 1

        monkeypatch.setattr(egress, "release_decision_context", held)

        def traced(_statement):
            # Every statement that a page or a set of pages is decided with, on any connection: the
            # page-body and the single-key metadata reads of a per-page decision are among them.
            self.seen["sweep_statements"] += getattr(sweeping, "depth", 0) > 0

        writer.connection.set_trace_callback(traced)
        connect = sqlite3.connect

        def connect_traced(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(traced)
            return conn

        monkeypatch.setattr(sqlite3, "connect", connect_traced)
        for name, owner, attribute in (
            # A vault store snapshot that joins none opens a reader: a pooled lend when served.
            ("readers", connection, "store_reader"),
            ("realpaths", os.path, "realpath"),
        ):
            monkeypatch.setattr(
                owner, attribute, self.counted(name, getattr(owner, attribute), deciding)
            )
        boundary = egress.disclosure_boundary

        @contextmanager
        def watched(vault_root, command_name, **options):
            with boundary(vault_root, command_name, **options) as collector:
                try:
                    yield collector
                finally:
                    if command_name == self.CORPUS_BOUNDARY:
                        self.seen["corpus_receipts"] += len(collector.outcomes) + len(collector.path_outcomes)

        monkeypatch.setattr(egress, "disclosure_boundary", watched)

    def counted(self, name, function, inside=None):
        def counting(*args, **kwargs):
            self.seen[name] += inside is None or getattr(inside, "depth", 0) > 0
            return function(*args, **kwargs)

        return counting

    def take(self):
        taken = {name: self.seen[name] for name in self.NAMES}
        self.seen.clear()
        return taken


def registry_state(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return rederive.read(reader)


def page_count(root):
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute("SELECT count(*) FROM pages").fetchone()[0]


def create(root, title):
    """A create that records a reviewed-none relation decision; the new page's path."""
    return commands.op_remember(
        root, title=title, summary="A page of the write-cost test.",
        content=f"## Observations\n\n- [finding] Revision 0 of {title} reads [[Note 2]].\n",
        relation_disposition="reviewed_none",
        relation_review_reason="a page of the write-cost test",
    )["path"]


def edit(root, path):
    commands.op_edit_memory(
        root, path=path, why="the cost of an edit",
        operation={
            "kind": "replace_string", "old_string": "Revision 0", "new_string": "Revision 1",
        },
    )


@pytest.mark.timeout(300)
def test_a_store_writes_decisions_do_not_grow_with_the_pages_under_one_policy_load(
    served, writer, monkeypatch  # noqa: F811
):
    """A write that decides each page of the vault one at a time, in the sweeps of its corpus and
    registry advisories, costs 14 times a file-mode write at 20,000 pages. The owner's decision of
    a page that only its scopes determine is one class verdict, so a create and an edit are measured
    at N and 2N pages, with each page also a file: the decisions and the sweeps' statements stay
    flat, and the corpus admission boundary, which no receipt is emitted from, records none.
    """
    grow(writer, 1, 24, on_disk=served)
    # Migration leaves a retired runtime weakly registered until cyclic GC runs. This fixture
    # binds a private writer, so measure with no serving runtime at either size.
    runtime._SERVING.pop(served, None)
    # The first write of a process loads what the later writes reuse.
    edit(served, create(served, "Warm-up"))
    counts = Counts(monkeypatch, writer)
    measured = []
    for title, more in (("First probe", 0), ("Second probe", 24)):
        if more:
            grow(writer, 1000, more, on_disk=served)
        pages = page_count(served)
        before = registry_state(served)
        counts.take()
        path = create(served, title)
        created = counts.take()
        edit(served, path)
        edited = counts.take()
        measured.append((pages, created, edited))
        assert registry_state(served) == before, "a note and its relation review move no target"
    (pages_n, create_n, edit_n), (pages_2n, create_2n, edit_2n) = measured
    grown = pages_2n - pages_n
    assert grown >= 24, measured
    for at_n, at_2n in ((create_n, create_2n), (edit_n, edit_2n)):
        # The page that a write itself changes may stay per page; a page of the vault may not.
        assert at_2n["decisions"] - at_n["decisions"] <= 2, measured
        # A per-page decision issues at least one statement (its snapshot, facts and page reads).
        assert at_2n["sweep_statements"] - at_n["sweep_statements"] < grown, measured
        assert at_n["corpus_receipts"] == at_2n["corpus_receipts"] == 0, measured
        for shared in ("loads", "authorizations", "snapshots"):
            assert at_2n[shared] <= at_n[shared], (shared, measured)
        # Under load a decision now and then resolves a path more; one per page is the defect.
        for per_set in ("readers", "realpaths"):
            assert at_2n[per_set] - at_n[per_set] < grown, (per_set, measured)
        assert at_n["indexes"] == at_2n["indexes"] == 1, measured


def emitted_receipts(root, monkeypatch, who, pages, *, before):
    """The disclosure payloads that a command's boundary emits for ``who``, who decides ``pages`` one at
    a time, then as a set, and builds the corpus context in it. ``before`` is what a write did before its
    sets were decided by scope class and its corpus boundary kept no receipt."""
    sent = []
    with monkeypatch.context() as patch:
        patch.setattr(
            receipts, "append_event",
            lambda _root, **event: sent.append((event["event_type"], json.dumps(event["payload"], sort_keys=True))),
        )
        if before:
            boundary = egress.disclosure_boundary

            @contextmanager
            def recording(vault_root, command_name, **options):
                with boundary(vault_root, command_name, **{**options, "sink": False}) as collector:
                    yield collector

            patch.setattr(egress, "disclosure_boundary", recording)
            patch.setattr(egress, "_bound_operation_decides_as", lambda *args: False)
        with request_scope(who), egress.disclosure_boundary(root, "remember") as collector:
            keep = egress.restricted_release_filter(root)
            assert keep is not None
            keep(pages[0])
            egress.admitted(keep, pages)
            semantic_contract.build_corpus_context_with_census(root)
            egress.emit_boundary_receipt(collector)
    return sent


def assert_receipts_unchanged(root, monkeypatch, who, pages):
    after = emitted_receipts(root, monkeypatch, who, pages, before=False)
    before = emitted_receipts(root, monkeypatch, who, pages, before=True)
    assert before and all(kind == "disclosure" for kind, _payload in before), before
    assert after == before
    return {outcome["decision"] for _kind, payload in before for outcome in json.loads(payload)["outcomes"]}


@pytest.mark.timeout(300)
def test_a_reads_emitted_receipt_is_the_one_it_emitted_before_the_corpus_boundary_kept_none(
    vault, monkeypatch  # noqa: F811
):
    """Defect that this guards: a corpus boundary that records nothing must leave the receipt of the command
    around it as it was, with the same outcomes (hashes, sizes, levels, scopes) in the same order. A restricted
    caller reads in file mode, where a page is released or withheld."""
    secret = "Knowledge Base/Notes/Secret.md"
    (vault / secret).write_text("---\ntitle: Secret\ntags: [secret]\n---\nWithheld from the external audience.\n")
    restrict_external(vault, "tags: [secret]")
    decisions = assert_receipts_unchanged(vault, monkeypatch, EXTERNAL, [ALPHA, BETA, secret])
    assert decisions == {"released", "withheld"}


@pytest.mark.timeout(300)
def test_a_writes_emitted_receipt_is_the_one_it_emitted_before_sets_took_the_class_route(
    served, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a set that a store-mode write decides by scope class, and a corpus boundary
    that records nothing, must leave the receipt of the write's own command as it was, outcome for outcome."""
    grow(writer, 1, 8, on_disk=served)
    restrict_external(served, "tags: [secret]")
    assert_receipts_unchanged(
        served, monkeypatch, owner_principal(surface="library"),
        ["Knowledge Base/Notes/Note 2.md", "Knowledge Base/Notes/Note 3.md", "Knowledge Base/Entities/People/Person 4.md", ALPHA],
    )


class SaveCounts:
    """The per-page work that a save may not do: enriching a page, deriving a whole corpus, walking the vault for
    the corpus census, building a link resolver (``resolver_builds`` counts every one, ``large_resolvers`` those
    built from more than ``LARGE`` entries, the whole-corpus ones: a resolver over a page or two is as cheap as a
    dict), and parsing frontmatter or reading a stored body for a page that the save did not change."""

    LARGE = 64
    NAMES = (
        "enrichments", "whole_derives", "census_walks", "resolver_builds", "large_resolvers",
        "frontmatter_parses", "body_reads", "disk_listings", "index_listings",
    )

    def __init__(self, monkeypatch):
        self.seen = Counter()
        for name, owner, attribute in (
            ("enrichments", semantic_contract, "enrich_page_state"),
            ("whole_derives", semantic_contract, "_context_from_state_map"),
            ("census_walks", semantic_contract, "_corpus_census"),
            ("disk_listings", semantic_contract, "_disk_page_census"),
            ("resolver_builds", vault_module.WikilinkResolver, "__init__"),
            ("frontmatter_parses", vault_module, "parse_frontmatter"),
        ):
            function = getattr(owner, attribute)

            def counting(*args, _name=name, _function=function, **kwargs):
                self.seen[_name] += 1
                return _function(*args, **kwargs)

            monkeypatch.setattr(owner, attribute, counting)
        page, bodies, sources = read.StoreSnapshot.page, read.StoreSnapshot.bodies, read.StoreSnapshot.page_sources

        def counted_page(view, rel):
            found = page(view, rel)
            # A page that the store holds is a body read; a miss reads none.
            self.seen["body_reads"] += found is not None
            return found

        def counted_bodies(view, rels):
            found = bodies(view, rels)
            self.seen["body_reads"] += len(found)
            return found

        def counted_sources(view):
            for found in sources(view):
                self.seen["body_reads"] += 1
                yield found

        monkeypatch.setattr(read.StoreSnapshot, "page", counted_page)
        monkeypatch.setattr(read.StoreSnapshot, "bodies", counted_bodies)
        monkeypatch.setattr(read.StoreSnapshot, "page_sources", counted_sources)
        pages = read.StoreSnapshot.pages

        def counted_pages(view, prefix=""):
            # The index areas are fixed folder names in the navigation layout.
            if prefix.rstrip("/").rsplit("/", 1)[-1] in {"Sources", "Notes", "Entities"}:
                self.seen["index_listings"] += 1
            return pages(view, prefix)

        monkeypatch.setattr(read.StoreSnapshot, "pages", counted_pages)
        from_entries = vault_module.WikilinkResolver.from_entries

        def counted_from_entries(vault_root, entries):
            entries = tuple(entries)
            self.seen["large_resolvers"] += len(entries) > self.LARGE
            return from_entries(vault_root, entries)

        monkeypatch.setattr(vault_module.WikilinkResolver, "from_entries", staticmethod(counted_from_entries))

    def take(self):
        taken = {name: self.seen[name] for name in self.NAMES}
        self.seen.clear()
        return taken


class EnrichmentTrace:
    """Which pages a measured save enriches, and where: ``corpus`` is ``(path, build index,
    supplied slot)`` for every enrichment a ``build_corpus_context_with_census`` loop runs, and
    ``page_states`` the paths enriched beside one — a save's own before/after/candidate states,
    which pay their parse whatever the memo says. The assertion message gets both lists whole,
    so a CI failure names every enriched path and the build that enriched it."""

    def __init__(self, monkeypatch):
        self.builds: list[bool] = []
        self.corpus: list[tuple[str, int, bool]] = []
        self.page_states: list[str] = []
        # Which build index the calling thread is inside: builds run on worker threads,
        # so a shared counter would attribute another thread's enrichments to a build.
        self._inside = threading.local()
        self._builds_lock = threading.Lock()
        build = semantic_contract.build_corpus_context_with_census
        enrich = semantic_contract.enrich_page_state

        def traced_build(*args, **kwargs):
            with self._builds_lock:
                self.builds.append(
                    kwargs.get("registry") is not None or kwargs.get("language_registry") is not None
                )
                self._inside.index = len(self.builds)
            try:
                return build(*args, **kwargs)
            finally:
                self._inside.index = 0

        def traced_enrich(root, state, *args, **kwargs):
            inside = getattr(self._inside, "index", 0)
            if inside:
                self.corpus.append((state.path, inside, self.builds[inside - 1]))
            else:
                self.page_states.append(state.path)
            return enrich(root, state, *args, **kwargs)

        monkeypatch.setattr(semantic_contract, "build_corpus_context_with_census", traced_build)
        monkeypatch.setattr(semantic_contract, "enrich_page_state", traced_enrich)


@pytest.mark.timeout(300)
def test_a_store_writes_corpus_derivation_does_not_grow_with_the_pages(
    served, writer, corpus_cache_on, monkeypatch  # noqa: F811
):
    """Defect that this guards: a save that enriches every page of the vault, or derives the whole corpus
    again for the page it adds, costs seconds at 20,000 pages. A create and an edit by the owner are
    measured at N and 2N pages, each page also a file, with a read by a restricted caller before each
    save, under a policy whose selector reads frontmatter so that the caller cannot admit the vault's
    type overlay as the owner can. Enrichments stay with the pages the save changes, and no whole
    corpus is derived, whatever the page count and whoever read in between. A restricted caller that
    overwrote the owner's enrichment would make every save after its read enrich every page. The corpus
    cache is on, as in a served vault: the suite defaults it off.

    The restricted caller's own read and a restricted caller's save are not measured. The resolvers that a
    save builds over the whole vault are held at zero by the test after this one.
    """
    grow(writer, 1, 70, on_disk=served)
    restrict_external(served, "tags: [secret]")

    def restricted_read():
        with request_scope(EXTERNAL):
            semantic_contract.build_corpus_context_with_census(served)

    edit(served, create(served, "Warm-up"))
    counts = SaveCounts(monkeypatch)
    measured = []
    for title, more in (("First probe", 0), ("Second probe", 70)):
        if more:
            grow(writer, 1000, more, on_disk=served)
            # The pages just committed are new to the corpus: the next save enriches them, and no more.
            edit(served, create(served, "Catch-up"))
        pages = page_count(served)
        restricted_read()
        counts.take()
        path = create(served, title)
        created = counts.take()
        restricted_read()
        counts.take()
        edit(served, path)
        edited = counts.take()
        measured.append((pages, created, edited))
    (pages_n, create_n, edit_n), (pages_2n, create_2n, edit_2n) = measured
    grown = pages_2n - pages_n
    report = json.dumps(measured)
    assert pages_n > counts.LARGE and grown >= 70, report
    for at_n, at_2n in ((create_n, create_2n), (edit_n, edit_2n)):
        # The pages a save changes are enriched; a page of the vault is not.
        assert at_2n["enrichments"] - at_n["enrichments"] <= 2, report
        # The page that a save adds or changes joins the corpus by the page delta, never a whole derivation.
        assert at_n["whole_derives"] == at_2n["whole_derives"] == 0, report
        # No resolver is built over the corpus's entries for a judged page, nor by the store commit.
        assert at_n["large_resolvers"] == at_2n["large_resolvers"] == 0, report


@pytest.mark.timeout(300)
def test_a_store_save_after_a_save_walks_no_page_and_builds_no_resolver_over_the_vault(
    served, writer, corpus_cache_on, monkeypatch  # noqa: F811
):
    """Defect that this guards: each store commit evicts the structural corpus, so the next save walks and
    reconciles every page again and builds a resolver over every page, twice. A create and an edit by the
    owner, after a save that warmed the corpus, are measured at N and 2N pages: the next save finds the corpus
    resident (the store's revision and a listing of the files that the store does not own prove it), runs no
    census of the vault's pages and builds no resolver over them, and the pages that it parses or reads from
    the store are the ones that it changes, whatever the page count."""
    grow(writer, 1, 70, on_disk=served)
    edit(served, create(served, "Warm-up"))
    counts = SaveCounts(monkeypatch)
    measured = []
    for title, more in (("First probe", 0), ("Second probe", 70)):
        if more:
            grow(writer, 1000, more, on_disk=served)
            # A bulk commit leaves the corpus to the next save's walk; that save is not measured.
            edit(served, create(served, "Catch-up"))
        pages = page_count(served)
        counts.take()
        path = create(served, title)
        created = counts.take()
        edit(served, path)
        edited = counts.take()
        measured.append((pages, created, edited))
    (pages_n, create_n, edit_n), (pages_2n, create_2n, edit_2n) = measured
    assert pages_n > SaveCounts.LARGE and pages_2n - pages_n >= 70, json.dumps(measured)
    broken = []
    for write_name, at_n, at_2n in (("create", create_n, create_2n), ("edit", edit_n, edit_2n)):
        for name in ("census_walks", "resolver_builds", "large_resolvers"):
            if at_n[name] or at_2n[name]:
                broken.append((write_name, name, at_n[name], at_2n[name]))
        # The pages that a save changes are parsed and read; a page of the vault is not.
        for name in ("frontmatter_parses", "body_reads"):
            if at_2n[name] - at_n[name] > 2:
                broken.append((write_name, name, at_n[name], at_2n[name]))
    assert not broken, f"(save, count, at N={pages_n} pages, at 2N={pages_2n}): {broken}"


@pytest.mark.timeout(300)
def test_warm_store_saves_share_the_disk_census_and_count_indexes_without_listing_pages(
    served, writer, corpus_cache_on, monkeypatch  # noqa: F811
):
    """A warm save must not relist the disk for both preflight and link resolution, or
    fetch every stored page's metadata just to count its folder in the index.
    """
    grow(writer, 1, 70, on_disk=served)
    edit(served, create(served, "Warm-up"))
    counts = SaveCounts(monkeypatch)
    measured = {}
    for title, more in (("First probe", 0), ("Second probe", 70)):
        if more:
            grow(writer, 1000, more, on_disk=served)
            edit(served, create(served, "Catch-up"))
        pages = page_count(served)
        counts.take()
        path = create(served, title)
        created = counts.take()
        edit(served, path)
        measured[pages] = (created, counts.take())

    pages_n, pages_2n = measured
    assert pages_n > SaveCounts.LARGE and pages_2n - pages_n >= 70, measured
    excessive = [
        (pages, operation, name, save[name], limit)
        for pages, saves in measured.items()
        for operation, save, disk_limit in zip(("create", "edit"), saves, (2, 1), strict=True)
        for name, limit in (("disk_listings", disk_limit), ("index_listings", 0))
        if save[name] > limit
    ]
    assert not excessive, f"(pages, save, count, observed, limit): {excessive}"


def _commit_reviewed_draft(root, number, between, *, while_validating=lambda: None):
    """Create a compiled page through a reviewed-none draft, with ``while_validating`` run after the
    creation's pre-boundary validation has judged the page and before it stamps the verdict, and
    ``between`` run after the validation and before the commit. Returns how many corpora the creation
    built and whether its in-boundary attempt reused the validation (``reused``) or judged the page
    again."""
    from test_relation_review import _source

    from evermatter import metrics, relation_review

    identity, path = f"00000000-0000-4000-8000-00000000010{number}", f"Knowledge Base/Notes/Insights/draft-{number}.md"
    source = _source(identity, title=f"Draft {number}")
    validation = relation_review.validate_creation_draft(
        root, path=path, source=source, draft_id=identity, operation="create",
    )
    builds = []
    build, prepare = semantic_contract.build_corpus_context_with_census, relation_review.prepare_commit_creation_draft

    def counted(*args, **kwargs):
        builds.append(1)
        return build(*args, **kwargs)

    def prepare_then_between(*args, **kwargs):
        prepared = prepare(*args, **kwargs)
        between()
        return prepared

    token = semantic_contract.corpus_validity_token

    def token_after(*args, **kwargs):
        while_validating()
        return token(*args, **kwargs)

    metrics.reset()
    semantic_contract.build_corpus_context_with_census = counted
    semantic_contract.corpus_validity_token = token_after
    relation_review.prepare_commit_creation_draft = prepare_then_between
    try:
        relation_review.commit_creation_draft(
            root, path=path, source=source, draft_id=identity, operation="create",
            relation_disposition="reviewed_none", relation_review_hash=validation.draft_hash,
            relation_review_reason="No matching relation in this draft",
        )
    finally:
        semantic_contract.build_corpus_context_with_census = build
        semantic_contract.corpus_validity_token = token
        relation_review.prepare_commit_creation_draft = prepare
    outcomes = {
        dict(entry["labels"])["outcome"]
        for entry in metrics.snapshot()["counters"]
        if entry["name"] == "evermatter_prevalidated_commit_total"
    }
    metrics.reset()
    assert len(outcomes) == 1, outcomes
    return len(builds), outcomes.pop()


@pytest.mark.timeout(300)
def test_a_store_creation_judges_its_page_again_only_when_the_store_or_its_policy_moved(
    served, writer  # noqa: F811
):
    """Defect that this guards: the creation's re-attempt inside the boundary reuses its preflight verdict
    only while the boundary's commit generation and a walk of the review files both stand, and in a store
    that walk reads the files that project the stored reviews, which grow with every governed create. In
    store mode the store's revision and its registry and policy identities decide it: a generation that
    other writers moved (a projector pass, a view reconcile) leaves the verdict reusable, and a commit, or
    a policy change, between the preflight and the commit judges the page again."""
    from evermatter import writer_lease

    grow(writer, 1, 8, on_disk=served)
    commits = []

    def commit_other():
        """Commit a page that differs from every earlier one, so each call moves the store."""
        commits.append(1)
        body = f"---\ntitle: Other\ntype: note\n---\n# Other\n\nEdit {len(commits)}.\n".encode()
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "other", puts=(write.PagePut("Knowledge Base/Notes/Other.md", body),),
        ))

    cases = (
        ("nothing between", lambda: None, (1, "reused")),
        (
            "another writer's boundary exits",
            lambda: writer_lease._bump_commit_generation(writer_lease.active_manager().config.state_dir, served),
            (1, "reused"),
        ),
        ("another page is committed to the store", commit_other, (2, "revalidated")),
        (
            "the access policy is replaced",
            lambda: (served / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Archive\n"),
            (2, "revalidated"),
        ),
    )
    seen = {name: _commit_reviewed_draft(served, number, between) for number, (name, between, _) in enumerate(cases)}
    expected = {name: answer for name, _, answer in cases}
    # A commit that lands after the entry, while the verdict is built and before it is stamped, is the
    # case that a census read at the stamp would miss: the stamp would stand on the later revision.
    during = "another page is committed while the verdict is built"
    seen[during] = _commit_reviewed_draft(served, len(cases), lambda: None, while_validating=commit_other)
    expected[during] = (2, "revalidated")
    assert seen == expected, "(corpus builds, outcome) for each event between the preflight and the commit"


@pytest.mark.timeout(300)
def test_a_store_save_after_a_full_corpus_rebuild_enriches_only_the_pages_that_changed(
    served, writer, corpus_cache_on, monkeypatch  # noqa: F811
):
    """Defect that this guards: the background corpus builder republishes the resident corpus with
    every page a fresh object, so a save after one finds no page it knows by identity and enriches
    the vault again — the preflight stall measured on a real deployment. The saves that surround a
    republish enrich only the pages that the commits changed, whatever the republish re-parsed."""
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    grow(writer, 1, 40, on_disk=served)
    edit(served, create(served, "Warm-up"))
    counts = SaveCounts(monkeypatch)
    counts.take()
    path = create(served, "First probe")
    counts.take()
    grow(writer, 100, 1, on_disk=served)
    # What the background builder leaves when it republishes: the resident context re-parsed whole,
    # every page's state a new object. The enrichment memo is not the publish's to drop.
    cache_key = semantic_contract._corpus_cache_key(served)
    with semantic_contract._CORPUS_CONTEXT_CACHE_LOCK:
        semantic_contract._CORPUS_CONTEXT_CACHE.pop(cache_key, None)
    assert semantic_contract.publish_store_corpus(served, wait=True)
    counts.take()
    trace = EnrichmentTrace(monkeypatch)
    edit(served, path)
    counts.take()
    # The measured save re-enriches only the pages the commits since the memo's context changed:
    # the note it targets and the entity committed beside it, plus the navigation and log pages
    # the intervening create rewrote — never a page the republish merely re-parsed. The save's
    # own before/after states enrich beside the corpus builds, whatever the memo says.
    assert {rel for rel, _build, _slot in trace.corpus} == {
        path,
        "Knowledge Base/Entities/People/Person 100.md",
        "Knowledge Base/index.md",
        "Knowledge Base/log.md",
        "Knowledge Base/Notes/index.md",
    }, (trace.corpus, trace.page_states)
    assert set(trace.page_states) == {path}, (trace.corpus, trace.page_states)


@pytest.mark.timeout(300)
def test_a_store_save_keeps_its_enrichment_memo_when_the_resident_corpus_moved_mid_build(
    served, writer, corpus_cache_on, monkeypatch  # noqa: F811
):
    """Defect that this guards: a commit or derivation batch that replaces the resident corpus while
    a save's enrichment build is running made the write gate drop the finished memo, so the next save
    enriched every page again. The memo is kept — its exact-hit check still keys it to the context
    the build started from — and the next save reuses what that context shares with the new one."""
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    grow(writer, 1, 40, on_disk=served)
    edit(served, create(served, "Warm-up"))
    cache_key = semantic_contract._corpus_cache_key(served)
    # A detached rebuild's corpus: every page a fresh object, the content the publish path leaves.
    built = semantic_contract.collect_store_corpus(served)
    assert built is not None
    # No memo may reach the measured save except the one the mid-build-swapped save writes: a
    # warm-up memo would let value reuse answer the save without the write gate ever mattering.
    semantic_contract._ENRICHED_CONTEXT_MEMO.clear()
    semantic_contract._PREPARED_ENRICHMENT.clear()
    enrich_page_state = semantic_contract.enrich_page_state
    moves = []

    def advance_resident_during_enrich(root, state, *args, **kwargs):
        # Each enrichment the build finishes is one the resident moved under: install another
        # fresh context object, the object a commit or a publish would have left.
        with semantic_contract._CORPUS_CONTEXT_CACHE_LOCK:
            moves.append(semantic_contract._CORPUS_CONTEXT_CACHE[cache_key][1])
            semantic_contract._CORPUS_CONTEXT_CACHE[cache_key] = (
                built.census, replace(built.context),
            )
            semantic_contract._CORPUS_CONTEXT_LANGUAGE_HASHES[cache_key] = built.language_hash
        return enrich_page_state(root, state, *args, **kwargs)

    monkeypatch.setattr(semantic_contract, "enrich_page_state", advance_resident_during_enrich)
    counts = SaveCounts(monkeypatch)
    counts.take()
    path = create(served, "Probe")
    assert moves, "the save enriched no page, so no build ran over a replaced resident corpus"
    counts.take()
    trace = EnrichmentTrace(monkeypatch)
    edit(served, path)
    counts.take()
    # Only what the probe's own commit wrote — the note plus its navigation and log updates —
    # may enrich: the memo the swapped save kept is the only one this save can stand on, and it
    # covers every other page's bytes.
    assert {rel for rel, _build, _slot in trace.corpus} == {
        path,
        "Knowledge Base/index.md",
        "Knowledge Base/log.md",
        "Knowledge Base/Notes/index.md",
    }, (trace.corpus, trace.page_states)
    assert set(trace.page_states) == {path}, (trace.corpus, trace.page_states)


@pytest.mark.timeout(300)
def test_a_store_save_replaces_an_enrichment_memo_whose_context_is_no_longer_resident(
    served, writer, corpus_cache_on, monkeypatch  # noqa: F811
):
    """Defect that this guards: the write gate kept the memo whose recorded census point was
    higher, but a point orders only inside the lineage that issued it, so a memo an older lineage
    or a switch arm left behind survived every later build — and every save enriched the vault
    again. The gate keeps an existing memo only while its context is the resident one and the
    build's is not; a memo on any other context serves only the builds already holding it."""
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    grow(writer, 1, 40, on_disk=served)
    edit(served, create(served, "Warm-up"))
    cache_key = semantic_contract._corpus_cache_key(served)
    (memo_key, stale), = (
        (key, memo)
        for key, memo in semantic_contract._ENRICHED_CONTEXT_MEMO.items()
        if key[0] == cache_key
    )
    with semantic_contract._CORPUS_CONTEXT_CACHE_LOCK:
        census, resident = semantic_contract._CORPUS_CONTEXT_CACHE[cache_key]
        # What a commit or a derivation batch leaves behind: the same census under a new context
        # object, which retires the context — and the census point — the memo stands at.
        semantic_contract._CORPUS_CONTEXT_CACHE[cache_key] = (census, replace(resident))
    # The memo the closed lineage left stays installed; the resident replacement just retired
    # its context, which the old gate's census-point comparison could not see.
    superseded = stale
    create(served, "Probe")
    kept = semantic_contract._ENRICHED_CONTEXT_MEMO[memo_key]
    assert kept is not superseded and kept[0] is not superseded[0], (kept, superseded)


@pytest.mark.timeout(300)
def test_a_store_save_leaves_a_memo_whose_context_is_resident_for_another_build(
    served, writer, corpus_cache_on, monkeypatch, caplog  # noqa: F811
):
    """The write gate's supersede arm: a build that finished on a retired context does not
    overwrite the memo of the context that is resident now — ``kept`` reports ``superseded``
    and the resident memo stays installed."""
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    grow(writer, 1, 40, on_disk=served)
    edit(served, create(served, "Warm-up"))
    cache_key = semantic_contract._corpus_cache_key(served)
    (memo_key,), = (
        (key,) for key in semantic_contract._ENRICHED_CONTEXT_MEMO if key[0] == cache_key
    )
    enrich_page_state = semantic_contract.enrich_page_state
    installed = {}

    def install_resident_memo(root, state, *args, **kwargs):
        # A rival build's commit lands under this build: a fresh resident context object and a
        # memo already keyed to it — what a faster publisher leaves for the same memo key.
        with semantic_contract._CORPUS_CONTEXT_CACHE_LOCK:
            if not installed:
                census, resident = semantic_contract._CORPUS_CONTEXT_CACHE[cache_key]
                moved = (census, replace(resident))
                semantic_contract._CORPUS_CONTEXT_CACHE[cache_key] = moved
                for key, memo in list(semantic_contract._ENRICHED_CONTEXT_MEMO.items()):
                    if key[0] == cache_key:
                        installed[key] = (moved[1], *memo[1:])
                        semantic_contract._ENRICHED_CONTEXT_MEMO[key] = installed[key]
        return enrich_page_state(root, state, *args, **kwargs)

    monkeypatch.setattr(semantic_contract, "enrich_page_state", install_resident_memo)
    caplog.set_level(logging.INFO, logger="evermatter.semantic_contract")
    create(served, "Probe")
    assert installed, "the save enriched no page, so the mid-build commit never landed"
    kept = semantic_contract._ENRICHED_CONTEXT_MEMO[memo_key]
    assert kept is installed[memo_key], "the resident context's memo was overwritten by the retired build"
    assert any(
        "kept=superseded" in record.getMessage() for record in caplog.records
    ), [record.getMessage() for record in caplog.records]
