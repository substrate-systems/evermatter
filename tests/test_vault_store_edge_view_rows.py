"""A graph read takes its pages' scopes from their stored rows, and decides as each page is decided alone.

`egress.edge_view` decides every page that the edges of a hub reach. The scopes of a plain page come from the row
that the derivation wrote (`scope_sets.placed_pages`), while the store proves that the row still describes the page.
Each verdict must be the one that the per-page chain gives, which never reads these rows.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import run_owed_work
from test_vault_store_migration import (  # noqa: F401
    build_indexes,
    migrate_apply,
    stop_writer,
    vault,
)
from test_vault_store_page_cut import backup_store, restore_store
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import FRAME, OPEN, SECRET, VIDEO, commit, page

from evermatter import find, published_admission
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import admitted_view, egress, lifecycle, policy, scope_sets
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.graph_released import governed_reads
from evermatter.vault_store import governed_views, read, rederive, sensitivity_lineage

VISIT = "Knowledge Base/Notes/Clinic Visit.md"
#: It cites the visit as its evidence, so it takes the visit's classes.
DIGEST = "Knowledge Base/Notes/Visit Digest.md"
PARTNER = RequestPrincipal(audience_id="partner", surface="mcp")
OWNER = owner_principal(surface="library")

PAGES = {
    OPEN: page("title: Open\ntype: note\n"),
    SECRET: page("title: Secret\ntype: note\ntags: [secret]\n"),
    VISIT: page("title: Clinic Visit\ntype: note\n"),
    DIGEST: page('title: Visit Digest\ntype: note\nevidence: ["[[Clinic Visit]]"]\n'),
    VIDEO: page("title: Video\ntype: source\n"),
}
FRAMES = {FRAME: page(f"title: Frame\ntype: source\nparent_media: {VIDEO.removesuffix('.md')}\n")}


def restrict(root, *, classes=True):
    """The external caller sees no page with the secret tag. With `classes`, neither it nor the partner sees a page of
    the health class."""
    restrict_external(root, 'tags: ["secret"]')
    if not classes:
        return
    governance = policy.governance_root(root)
    (governance / "scopes" / "clinic.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC0\nname: Clinic\nsensitivity: [\"health\"]\n"
    )
    for audience, rule in (("external", "01ARZ3NDEKTSV4RRFFQ69G5FC1"), ("partner", "01ARZ3NDEKTSV4RRFFQ69G5FC2")):
        (governance / "rules" / f"clinic-{audience}.yaml").write_text(
            f"governance_version: 1\nid: {rule}\n"
            f'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FC0"]\naudience: {audience}\nceiling: 0\n'
        )


def arrange(root, bound, *, classes=True):
    restrict(root, classes=classes)
    commit(bound, PAGES)
    commit(bound, FRAMES)
    run_owed_work(root, bound)


def graph_verdicts(root, who, paths, route):
    """`who`'s verdict for each path in a new request, and the paths whose scopes came from a stored row.

    `route` is "rows" for the graph read as it is, "facts" for the set decision without the rows, and "alone" for
    the per-page chain.
    """
    placed, real = set(), scope_sets.placed_pages

    def asked(*arguments):
        found = {} if route == "facts" else real(*arguments)
        placed.update(found)
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scope_sets, "placed_pages", asked)
        with request_scope(who), read.request_snapshot(root), governed_reads(root):
            keep = egress.edge_view(root, find.caller_admission(root))
            if keep is None:
                return dict.fromkeys(paths, True), placed
            if route == "alone":
                return {path: keep(path) for path in paths}, placed
            offered = published_admission.admission_of(keep)
            return {path: verdict for path, (verdict, _local) in offered.decide_many(paths).items()}, placed


def all_paths(root):
    with read.snapshot(root) as view:
        return sorted({*view.page_paths(), "Knowledge Base/Notes/Not Stored.md"})


def agreed(root, label):
    """Each caller's verdicts, asked in turn, after a check that all three routes give the same ones."""
    paths, found = all_paths(root), {}
    for name, who in (("external", EXTERNAL), ("partner", PARTNER), ("owner", OWNER), ("external again", EXTERNAL)):
        by_rows, placed = graph_verdicts(root, who, paths, "rows")
        by_facts, none = graph_verdicts(root, who, paths, "facts")
        alone, _ = graph_verdicts(root, who, paths, "alone")
        assert not none
        assert by_rows == by_facts == alone, (label, name)
        found[name] = (by_rows, placed)
    assert found["external"] == found["external again"], label
    return found


def retitled(title, front="", body=""):
    return page(f"title: {title}\ntype: note\n{front}") + body.encode()


#: Each change, and the page whose verdict it changes for the external caller; None when it changes no verdict.
CHANGES = {
    "page save that changes no scope": ({OPEN: retitled("Open", body="One more line.\n")}, None),
    "page save that adds the tag": ({OPEN: retitled("Open", "tags: [secret]\n")}, OPEN),
    "page save that drops the tag": ({SECRET: retitled("Secret")}, SECRET),
    "class set on the cited page": ({VISIT: retitled("Clinic Visit", "sensitivity: [health]\n")}, DIGEST),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_graph_read_decides_from_the_rows_as_each_page_alone_after_a_commit(stored, writer, change):
    """Defect: a page released by a row that a save, a class or a class of a cited page has overtaken.

    The verdicts are compared before the change, while the store owes the change's work, and after it."""
    arrange(stored, writer)
    before = agreed(stored, "before")
    assert {OPEN, SECRET, VISIT, DIGEST} <= before["external"][1], "the rows place the plain pages"
    assert before["external"][0][OPEN] and not before["external"][0][SECRET]

    pages, changed = CHANGES[change]
    commit(writer, pages)
    owed = agreed(stored, "owed")
    run_owed_work(stored, writer)
    after = agreed(stored, "settled")

    assert {OPEN, SECRET, VISIT, DIGEST} <= after["external"][1]
    differing = {path for path, verdict in after["external"][0].items() if verdict != before["external"][0][path]}
    assert (changed in differing) if changed else not differing
    if change == "class set on the cited page":
        assert DIGEST not in owed["external"][1], "an owed class is no class, so no row may stand for it"
        assert not owed["external"][0][DIGEST] and not owed["partner"][0][DIGEST]
        # Two callers of one store: the partner may see the tagged page and not the classed ones.
        assert after["partner"][0][SECRET] and not after["partner"][0][DIGEST]


def test_a_removed_class_releases_the_citing_page_only_once_its_row_is_current(stored, writer):
    arrange(stored, writer)
    commit(writer, {VISIT: retitled("Clinic Visit", "sensitivity: [health]\n")})
    run_owed_work(stored, writer)
    classed = agreed(stored, "classed")
    assert not classed["external"][0][DIGEST] and DIGEST in classed["external"][1]

    commit(writer, {VISIT: PAGES[VISIT]})
    agreed(stored, "removal owed")
    run_owed_work(stored, writer)
    removed = agreed(stored, "removed")
    assert removed["external"][0][DIGEST] and DIGEST in removed["external"][1]


def test_a_policy_change_and_each_batch_of_its_scope_pass_take_no_row_of_the_old_policy(stored, writer):
    """Defect: a row of the earlier policy that still places a page, or a half-finished pass that mixes the two."""
    from evermatter.vault_store import scope_pass

    arrange(stored, writer)
    assert agreed(stored, "before")["external"][0][OPEN]
    scope = policy.governance_root(stored) / "scopes" / "secret.yaml"
    scope.write_text(scope.read_text().replace('tags: ["secret"]', 'paths: ["Notes/Open.md"]'))

    changed = agreed(stored, "no batch yet")
    assert not changed["external"][0][OPEN] and changed["external"][0][SECRET]
    assert not changed["external"][1], "no stored row carries the new policy's epoch"
    retry, partly = scope_pass.Retry(), 0
    while scope_pass.pending(writer.connection, stored, retry) == rederive.READY:
        scope_pass.settle(stored, writer, retry, batch=3)
        seen = agreed(stored, "during the pass")
        assert seen["external"][0] == changed["external"][0]
        partly += bool(seen["external"][1]) and OPEN not in seen["external"][1]
    assert partly, "at least one batch leaves pages to the chain while others have their row"
    assert OPEN in agreed(stored, "after")["external"][1]


def test_a_store_restored_to_an_older_copy_answers_from_the_older_rows(vault, tmp_path):
    """The restored store reaches the revision of the one that it replaced, with other pages behind it."""
    restrict(vault)
    for path, body in PAGES.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(body)
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    def committed(pages):
        with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
            bound = CollectionWriter(vault, handle)
            commit(bound, pages)
            run_owed_work(vault, bound)

    committed({OPEN: retitled("Open", body="First.\n")})
    backup = tmp_path / "store-backup.sqlite"
    backup_store(vault, backup)
    committed({OPEN: retitled("Open", "tags: [secret]\n")})
    hidden = agreed(vault, "before the restore")
    assert not hidden["external"][0][OPEN] and OPEN in hidden["external"][1]

    before = os.stat(connection.store_path(vault))
    stop_writer()
    restore_store(vault, backup)
    after = os.stat(connection.store_path(vault))
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    committed({SECRET: retitled("Secret")})
    restored = agreed(vault, "after the restore")
    assert restored["external"][0][OPEN] and restored["external"][0][SECRET]
    assert {OPEN, SECRET} <= restored["external"][1]


def placed_in_a_request(root, who, paths, compiled=None, *, build=True):
    with request_scope(who), read.request_snapshot(root), read.snapshot(root) as snapshot:
        if build:
            snapshot.governed()
        return scope_sets.placed_pages(root, paths, compiled or policy.load(root))


def test_a_row_places_a_page_only_while_each_part_of_its_proof_holds(stored, writer):
    """Each part of the proof that the row describes the page now, broken one at a time."""
    arrange(stored, writer)
    paths = [OPEN, SECRET, DIGEST, VIDEO, FRAME]
    whole = {OPEN, SECRET, DIGEST, VIDEO}
    found = placed_in_a_request(stored, EXTERNAL, paths)
    assert set(found) == whole, "a frame takes its scopes from its video, so the chain decides it"
    assert not found[OPEN].scope_ids and found[SECRET].scope_ids
    with read.snapshot(stored) as snapshot:
        for path, row in found.items():
            assert (row.sha256, row.size) == snapshot.connection.execute(
                "SELECT sha256, size FROM store_pages WHERE path = ?", (path,)
            ).fetchone()

    def broken(statement, arguments, repair):
        with writer.handle.transaction() as tx:
            tx.execute(statement, arguments)
        try:
            return set(placed_in_a_request(stored, EXTERNAL, paths))
        finally:
            with writer.handle.transaction() as tx:
                tx.execute(*repair)

    kept = writer.connection.execute(
        "SELECT sha256, epoch FROM page_scope_set WHERE path = ?", (OPEN,)).fetchone()
    assert broken("UPDATE page_scope_set SET sha256 = 'earlier' WHERE path = ?", (OPEN,),
                  ("UPDATE page_scope_set SET sha256 = ? WHERE path = ?", (kept[0], OPEN))) == whole - {OPEN}
    assert broken("UPDATE page_scope_set SET epoch = 'another' WHERE path = ?", (OPEN,),
                  ("UPDATE page_scope_set SET epoch = ? WHERE path = ?", (kept[1], OPEN))) == whole - {OPEN}
    assert broken("INSERT INTO scope_set_queue(path) VALUES (?)", (OPEN,),
                  ("DELETE FROM scope_set_queue", ())) == whole - {OPEN}
    # The classes were published again since the row was written.
    assert broken("UPDATE sensitivity_items SET generation = generation + 1 WHERE key = ?", (DIGEST,),
                  ("UPDATE sensitivity_items SET generation = generation - 1 WHERE key = ?", (DIGEST,)),
                  ) == whole - {DIGEST}
    # A row that names a set which the store does not hold places nothing.
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM scope_set WHERE scope_set_id = (SELECT scope_set_id FROM page_scope_set WHERE path = ?)",
                   (SECRET,))
    assert set(placed_in_a_request(stored, EXTERNAL, paths)) == whole - {SECRET}


def test_a_pages_classes_are_settled_only_for_its_bytes_its_generation_and_while_nothing_is_owed(stored, writer):
    arrange(stored, writer)
    condition = sensitivity_lineage.settled_sql("s.path", "s.sha256", "s.sensitivity_generation")

    def settled(statement=None):
        """The pages whose classes are settled after `statement`, which is then taken back."""
        conn = writer.connection
        conn.execute("SAVEPOINT broken")
        try:
            if statement:
                assert conn.execute(statement, (DIGEST,)).rowcount == 1
            return {path for (path,) in conn.execute(f"SELECT s.path FROM page_scope_set s WHERE {condition}")}
        finally:
            conn.execute("ROLLBACK TO broken")
            conn.execute("RELEASE broken")

    whole = settled()
    assert {OPEN, SECRET, VISIT, DIGEST} <= whole
    for statement in (
        "UPDATE sensitivity_items SET generation = generation + 1 WHERE key = ?",
        "UPDATE sensitivity_items SET content = 'earlier' WHERE key = ?",
        "DELETE FROM sensitivity_items WHERE key = ?",
        f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)",
    ):
        assert settled(statement) == whole - {DIGEST}, statement


def test_a_row_places_a_page_only_for_the_caller_and_the_policy_of_the_requests_view(stored, writer):
    arrange(stored, writer)
    paths = [OPEN, SECRET]
    compiled = policy.load(stored)
    assert set(placed_in_a_request(stored, EXTERNAL, paths, compiled)) == set(paths)
    # No view was built, or it was built for a caller that nothing withholds a page from.
    assert placed_in_a_request(stored, EXTERNAL, paths, compiled, build=False) == {}
    assert placed_in_a_request(stored, OWNER, paths, compiled) == {}
    # Outside a request nothing holds the snapshot that the rows were proven in.
    with request_scope(EXTERNAL):
        assert scope_sets.placed_pages(stored, paths, compiled) == {}
    # The view of one caller answers no other caller in the same snapshot.
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        snapshot.governed()
        view = governed_views.bound(snapshot.connection)
        assert view.row_basis(compiled) is not None
        with request_scope(PARTNER):
            assert view.row_basis(compiled) is None
    scope = policy.governance_root(stored) / "scopes" / "secret.yaml"
    scope.write_text(scope.read_text().replace('"secret"', '"other"'))
    assert placed_in_a_request(stored, EXTERNAL, paths, compiled) == {}, "the view holds the later policy"
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        snapshot.governed()
        view = governed_views.bound(snapshot.connection)
        assert view.row_basis(policy.load(stored)) is not None and view.row_basis(compiled) is None


def test_a_frame_is_left_to_the_chain(stored, writer):
    """Its row says what its parent's scopes were, and the chain reads the parent."""
    arrange(stored, writer, classes=False)
    with read.snapshot(stored) as snapshot:
        parents = dict(snapshot.connection.execute("SELECT path, inherit_path FROM page_scope_set WHERE state='resolved'"))
    assert parents[FRAME] == VIDEO and parents[VIDEO] is None
    assert set(placed_in_a_request(stored, EXTERNAL, [VIDEO, FRAME])) == {VIDEO}


def test_a_page_that_the_view_overrides_is_left_to_the_chain(stored, writer, monkeypatch):
    """A tombstone withholds its page whatever the page's row says, also when a set decision asks for the row."""
    arrange(stored, writer)
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda _root: frozenset({OPEN}))
    assert set(placed_in_a_request(stored, EXTERNAL, [OPEN, SECRET])) == {SECRET}
    assert not agreed(stored, "tombstone")["external"][0][OPEN]


def exclude(root, *paths):
    """The access file, which excludes `paths` for every caller."""
    access_file = root / "Knowledge Base" / "_access.yaml"
    entries = "".join(f"  - {path.removeprefix('Knowledge Base/')}\n" for path in paths)
    access_file.write_text(f"excluded:\n{entries}", encoding="utf-8")
    return access_file


def test_a_page_that_the_access_file_excludes_is_withheld_though_its_row_places_it(stored, writer):
    """Defect: a page that the file excludes, shown by the scopes of its row. No row holds the exclusion.

    An excluded video lends its frame no scopes either. The owner keeps both pages, and the file's removal counts
    with the next request.
    """
    arrange(stored, writer)
    before = agreed(stored, "before")
    assert all(before["external"][0][path] for path in (OPEN, VIDEO, FRAME))

    access_file = exclude(stored, OPEN, VIDEO)
    excluded = agreed(stored, "excluded")
    for caller in ("external", "partner"):
        verdicts, placed = excluded[caller]
        assert {OPEN, VIDEO} <= placed, "the rows still place the pages"
        withheld = {path for path, verdict in verdicts.items() if not verdict}
        assert withheld == {OPEN, VIDEO, FRAME} | {
            path for path, verdict in before[caller][0].items() if not verdict}
    assert excluded["owner"] == before["owner"]

    access_file.unlink()
    assert agreed(stored, "exclusion removed") == before


def test_a_path_that_the_store_does_not_own_as_a_page_is_left_to_the_chain(stored, writer, monkeypatch):
    """A collection file keeps its own rule, and a store without the class tables proves no class."""
    arrange(stored, writer)
    real = read.owned_as_pages
    monkeypatch.setattr(read, "owned_as_pages", lambda root, paths: {**real(root, paths), OPEN: False})
    assert set(placed_in_a_request(stored, EXTERNAL, [OPEN, SECRET])) == {SECRET}
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        snapshot.governed()
        monkeypatch.setattr(sensitivity_lineage, "owner_tables_present", lambda _conn: False)
        assert scope_sets.placed_pages(stored, [OPEN, SECRET], policy.load(stored)) == {}


@pytest.mark.parametrize("overridden", [True, False])
def test_a_captured_file_that_a_row_places_still_follows_the_page_beside_it(stored, writer, monkeypatch, overridden):
    """Its row holds the file's own scopes alone. Without `overridden`, the view names no exception, so the row of the
    withheld file is read too, and the page beside it must still decide."""
    arrange(stored, writer)
    folder = "Knowledge Base/Sources/Other"
    commit(writer, {
        f"{folder}/clay.md": page("title: Clay\ntype: source\n"),
        f"{folder}/clay-notes.md": page("title: About clay\ntype: source\ntags: [secret]\n"),
        f"{folder}/kiln.md": page("title: Kiln\ntype: source\n"),
        f"{folder}/kiln-notes.md": page("title: About the kiln\ntype: source\n"),
    })
    run_owed_work(stored, writer)
    if not overridden:
        real = admitted_view.AdmittedView.row_basis
        monkeypatch.setattr(admitted_view.AdmittedView, "row_basis", lambda self, compiled: (
            None if (basis := real(self, compiled)) is None else (basis[0], frozenset())))

    verdicts, placed = agreed(stored, "captured files")["external"]
    assert (verdicts[f"{folder}/clay.md"], verdicts[f"{folder}/kiln.md"]) == (False, True)
    assert f"{folder}/kiln.md" in placed and (f"{folder}/clay.md" in placed) is not overridden


def test_an_import_report_is_placed_by_no_row_and_stays_the_owners(stored, writer):
    """Its name alone decides it, so the rows, the computed scopes and the single decision give one answer."""
    arrange(stored, writer)
    report = "Knowledge Base/_Adoption/2026-01-02-adoption-run-a1.md"
    commit(writer, {report: page("title: Import\ntype: note\n")})
    run_owed_work(stored, writer)
    found = agreed(stored, "import report")
    for name, allowed in (("external", False), ("partner", False), ("owner", True)):
        verdicts, placed = found[name]
        assert verdicts[report] is allowed and report not in placed, name
    with request_scope(EXTERNAL), read.request_snapshot(stored):
        for named in (egress.visible_page_filter, egress.restricted_release_filter, egress.release_walk_filter):
            keep = named(stored)
            decided = published_admission.admission_of(keep).decide_many([report, OPEN])
            assert {path: verdict for path, (verdict, _local) in decided.items()} == {report: False, OPEN: True}
            assert not keep(report)


def test_the_first_batch_reads_the_rows_of_every_page_that_the_reader_named(stored, writer, monkeypatch):
    """A name that is no page in the store, or no path at all, stays with the per-path chain."""
    arrange(stored, writer)
    statements, real = [], scope_sets._placed
    monkeypatch.setattr(scope_sets, "_placed", lambda *arguments: statements.append(1) or real(*arguments))
    odd = ["Notes/Nowhere.md", "/outside.md", "../above.md", "", "a\x00b", "Notes//x.md"]
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        snapshot.governed()
        with published_admission.deciding([OPEN, SECRET, *odd]):
            found = {path: scope_sets.placed_pages(stored, [path], policy.load(stored)) for path in (OPEN, SECRET, *odd)}
    assert len(statements) == 1
    assert {path for path, rows in found.items() if rows} == {OPEN, SECRET}
    assert found[SECRET] == placed_in_a_request(stored, EXTERNAL, [SECRET])


def test_an_edge_view_outside_a_governed_read_takes_no_rows(stored, writer, monkeypatch):
    """Nothing built the request's admitted view, so nothing says which rows describe the policy of this request."""
    arrange(stored, writer)
    placed, real = [], scope_sets.placed_pages
    monkeypatch.setattr(scope_sets, "placed_pages", lambda *given: placed.append(real(*given)) or placed[-1])

    def decided():
        view = egress.edge_view(stored, find.caller_admission(stored))
        answers = published_admission.admission_of(view).decide_many([OPEN, SECRET], False)
        return {path: answer[0] for path, answer in answers.items()}

    with request_scope(EXTERNAL), read.request_snapshot(stored):
        assert decided() == {OPEN: True, SECRET: False} and placed and not any(placed)
    with request_scope(EXTERNAL), read.request_snapshot(stored), governed_reads(stored):
        assert decided() == {OPEN: True, SECRET: False} and set().union(*placed) == {OPEN, SECRET}


def test_only_a_graph_reads_own_set_decision_takes_the_rows(stored, writer, monkeypatch):
    """The filter of a finished answer computes each page's scopes itself, so it stays a check of the rows. A verdict
    that a reader keeps after the request never comes from a row either."""
    arrange(stored, writer)
    asked, real = [], scope_sets.placed_pages
    monkeypatch.setattr(scope_sets, "placed_pages", lambda *arguments: asked.append(1) or real(*arguments))
    with request_scope(EXTERNAL), read.request_snapshot(stored), governed_reads(stored):
        for keep in (egress.visible_page_filter(stored), egress.restricted_release_filter(stored)):
            published_admission.admission_of(keep).decide_many([OPEN, SECRET])
        offered = published_admission.admission_of(egress.edge_view(stored, find.caller_admission(stored)))
        offered.decide_many([OPEN, SECRET], True)
        assert not asked
        offered.decide_many([OPEN, SECRET])
        assert asked


@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize("classes", [False, True])
def test_a_graph_read_records_the_outcomes_that_it_records_without_the_rows(stored, writer, classes, excluded):
    """A receipt names the hash and the size of the bytes that were decided, which the row's page supplies.

    A page that the access file excludes is refused before its scopes decide, so it gets no outcome."""
    arrange(stored, writer, classes=classes)
    if excluded:
        exclude(stored, OPEN)
    paths = all_paths(stored)

    def recorded(route):
        with request_scope(EXTERNAL), egress.disclosure_boundary(stored, "find"):
            verdicts, placed = graph_verdicts(stored, EXTERNAL, paths, route)
            outcomes = sorted(json.dumps(found.value, sort_keys=True) for found in egress._collector().outcomes)
        return verdicts, outcomes, placed

    verdicts, outcomes, placed = recorded("rows")
    assert {OPEN, SECRET} <= placed and outcomes
    recorded_open = any(hashlib.sha256(PAGES[OPEN]).hexdigest() in outcome for outcome in outcomes)
    assert (verdicts[OPEN], recorded_open) == (not excluded, not excluded)
    assert (verdicts, outcomes, set()) == recorded("facts")


def test_the_release_decision_alone_refuses_an_excluded_page_and_records_no_outcome_for_it(stored, writer):
    """The content decision refuses such a page first, so the release decision must hold without it."""
    arrange(stored, writer)
    exclude(stored, OPEN)
    with (
        request_scope(EXTERNAL), egress.disclosure_boundary(stored, "find"), read.request_snapshot(stored),
        governed_reads(stored),
    ):
        release = published_admission.admission_of(egress.visible_page_filter(stored))
        token = egress._SCOPES_FROM_ROWS.set(True)
        try:
            decided = release.decide_many([OPEN, SECRET, VISIT])
        finally:
            egress._SCOPES_FROM_ROWS.reset(token)
        recorded = {found.value.get("content_hash") for found in egress._collector().outcomes}
    assert {path: verdict for path, (verdict, _local) in decided.items()} == {OPEN: False, SECRET: False, VISIT: True}
    hashes = {path: hashlib.sha256(PAGES[path]).hexdigest() for path in (OPEN, SECRET)}
    assert hashes[SECRET] in recorded and hashes[OPEN] not in recorded


def test_callers_that_read_at_once_each_get_their_own_verdicts(stored, writer):
    arrange(stored, writer)
    commit(writer, {VISIT: retitled("Clinic Visit", "sensitivity: [health]\n")})
    run_owed_work(stored, writer)
    paths = all_paths(stored)
    callers = [EXTERNAL, PARTNER, OWNER] * 4
    alone = {who.audience_id: graph_verdicts(stored, who, paths, "alone")[0] for who in callers[:3]}
    assert alone["external"] != alone["partner"] != alone[OWNER.audience_id]

    def read_as(who):
        with request_scope(who), read.request_snapshot(stored), governed_reads(stored):
            keep = egress.edge_view(stored, find.caller_admission(stored))
            if keep is None:
                return dict.fromkeys(paths, True)
            decided = published_admission.admission_of(keep).decide_many(paths)
            return {path: verdict for path, (verdict, _local) in decided.items()}

    with ThreadPoolExecutor(max_workers=3) as pool:
        for who, seen in zip(callers, pool.map(read_as, callers), strict=True):
            assert seen == alone[who.audience_id], who.audience_id
