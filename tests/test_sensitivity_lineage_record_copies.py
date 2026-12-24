"""A copy of a page that a writer of records made: its text says nothing of the classes that the rows have."""

from __future__ import annotations

import hashlib
import io
from contextlib import contextmanager

import pytest
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, log_manifest_text, manifest_text
from test_document_containers import container_bytes
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import (
    CHART,
    CLINIC,
    DIGEST,
    EMBEDS,
    HEALTH,
    LABELLED,
    OPEN,
    OWNER,
    SUMMARY,
    cites,
    note,
    reads_as_fresh,
    record_file,
    settle_lineage,
    withheld_from_external,
)
from test_sensitivity_lineage_pages_without_graph_rows import (
    PLAIN,
    downloads,
    release_without_graphless_text,
    settled,
    to_trash,
)
from test_sensitivity_lineage_trailing_paths import finish_upgrade
from test_sensitivity_lineage_unindexed_bodies import not_indexed
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, memory_refs, preserve, record_formats, reserved_paths, sensitivity_classes
from evermatter.collection_store import connection, preview, views
from evermatter.collection_store.governance import OperationAuthorization
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import egress, policy, tool
from evermatter.governance.principal import request_scope
from evermatter.governance.tool import op_govern_memory
from evermatter.vault_store import rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(240)

RECORDS = "Knowledge Base/Records"
ROW_ID = "00000000-0000-4000-8000-00000000c001"
#: Where a copy can lie: the trash, a file that the store does not own, an ordinary page, and a folder of the Records
#: layer that no collection has.
PLACES = ("Knowledge Base/_trash/2026-12-01", "Reference/Harbour", "Knowledge Base/Notes", f"{RECORDS}/Harbour")
#: A log that its owner wrote by hand. It has no mark that a writer of records made.
BY_HAND = note("title: Tide Log\ntype: note\n", "## 2026-12-01\n\n- height: 3\n")


#: The mark that a log has above each block.
MARK = f"<!-- exomem-record-id: {ROW_ID} -->"


@pytest.mark.parametrize(("fields", "body", "marked"), [
    ({}, f"## Walk\n{MARK}\n\n- height: 3\n", True),
    ({}, f"The writer puts `{MARK}` above each block.\n", False),
    ({}, f"```\n{MARK}\n```\n", False),
    ({}, f"```\n{MARK}\n```\n\n{MARK}\n", True),
    ({"type": "record", "collection_id": CID, "record_id": ROW_ID}, "", True),
    ({"type": "note", "collection_id": CID, "record_id": ROW_ID}, "", False),
    ({"type": "record", "collection_id": CID, "record_id": "the third"}, "", False),
    ({"type": "record", "record_id": ROW_ID}, "", False),
    ({record_formats.VIEW_STAMP_FIELD: "any"}, "", True),
    ({"type": "held-record", "collection_id": CID, "held_id": ROW_ID}, "", True),
    ({"type": "held-record", "collection_id": CID}, "", False),
    ({}, f"---\ndescription: |\n  ```\n---\n\n{MARK}\n", True),
    ({}, f"```\n---\n{MARK}\n```\n", False),
], ids=["a block of a log", "a mark in a sentence", "a mark in an example", "a mark after an example", "a row's page",
        "another type", "no row identity", "no collection", "a view", "a refused row", "no identity of a refused row",
        "a mark after a header with a fence", "a mark in an example with a rule"])
def test_only_the_marks_of_the_writers_make_a_page_record_text(fields, body, marked):
    """An ordinary note that explains the format, or that uses the same field names, is no copy."""
    assert (record_formats.record_text(fields, body.encode()) is not None) == marked


def collection(bound, name, text, **fields):
    """A collection of the store with one row, without any class."""
    identity, page = memory_refs.new_id(), f"{RECORDS}/{name}/_collection.md"
    folder = (bound.root / page).parent
    earlier = set(folder.rglob("*.md"))
    with request_scope(OWNER):
        bound.create_collection(
            page, text.replace(CID, identity).replace("title: Work", f"title: {name}"), why="fixture", scaffold=False,
        )
        bound.append_record(identity, item={"title": f"{name} one", **fields}, item_key=ROW_ID, why="fixture")
        settled(bound.root, bound)  # A new collection owes the pages of its folder, and its views wait for them.
        views.drain_pending(bound)
    refresh(bound, *(path.relative_to(bound.root).as_posix() for path in set(folder.rglob("*.md")) - earlier))
    return identity, page


def refresh(bound, *paths):
    write.commit(bound, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "outside refresh", refresh=paths))


def put(root, bound, files):
    """Save `files` as pages of the store, or as files that it does not own."""
    outside = {path: body for path, body in files.items() if not path.startswith(PLACES[0]) and "/Notes/" not in path}
    for path, body in outside.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(body)
    if pages := {path: body for path, body in files.items() if path not in outside}:
        commit(bound, pages)
    if outside:
        refresh(bound, *outside)


def copied(name, body):
    return {f"{place}/{name}.md": body for place in PLACES}


def test_a_copy_of_a_record_page_is_withheld(served, writer, monkeypatch):  # noqa: F811
    """Defect: a copy of a log, of a row's page or of a summary under another name held no class, so it was served with
    the text of rows that the store may withhold. A copy of a summary that keeps its identity takes the classes of the
    rows. A page that shows a mark as an example is no copy."""
    restrict_external(served, HEALTH)
    _, walks = collection(writer, "Walks", log_manifest_text(), details=[])
    _, visits = collection(writer, "Visits", manifest_text())
    summary, tides = collection(writer, "Tides", sqlite_text(manifest_text()))
    log = walks.replace("_collection", "Log")
    [(row,)] = writer.connection.execute(
        "SELECT view_path FROM item_rows WHERE view_path LIKE ?", (visits.replace("_collection.md", "%"),),
    ).fetchall()
    tides = (served / tides).read_bytes()
    marker = f"<!-- exomem-record-id: {ROW_ID} -->"
    assert marker in (served / log).read_text() and b"exomem_view:" in tides and summary.encode() in tides
    copies = {
        **copied("Walks backup", (served / log).read_bytes()),
        **copied("Walks before the store", note(
            "title: Walks\ntype: note\n", f"### One\n<!-- exomem-record-id: {memory_refs.new_id()} -->\n\n- Title: One\n",
        )),
        **copied("Visit one backup", (served / row).read_bytes()),
        **copied("Tides of another", tides.replace(summary.encode(), memory_refs.new_id().encode())),
        **copied("Tides backup", tides.replace(f"exomem_id: {summary}\n".encode(), b"")),
    }
    with_identity = copied("Tides moved", tides)
    examples = copied("How a log looks", note(
        "title: How a log looks\ntype: note\ncollection_id: walks\n", f"In a line: {marker}\n\n```\n{marker}\n```\n",
    ))
    by_hand = copied("Tide log backup", BY_HAND)
    in_layer = {path for path in {**with_identity, **examples, **by_hand} if path.startswith(RECORDS)}
    citers = {f"Knowledge Base/Notes/Citer {n}.md": path for n, path in enumerate([*copies, *examples])}
    commit(writer, {OPEN: PLAIN, SUMMARY: PLAIN, DIGEST: cites("Visit Digest", "Notes/Visit Summary"), **{
        citer: cites(f"Citer {n}", path.removesuffix(".md")) for n, (citer, path) in enumerate(citers.items())
    }})
    settled(served, writer)
    every = [row, *copies, *with_identity, *examples, *by_hand, *citers, OPEN]
    assert withheld_from_external(served, [OPEN, SUMMARY, DIGEST, *citers]) == set()
    with not_indexed(monkeypatch):
        commit(writer, {SUMMARY: (served / log).read_bytes()})
        assert withheld_from_external(served, [OPEN, SUMMARY, DIGEST]) == {SUMMARY, DIGEST}, "a note that becomes a copy"

    strays = {path for path in copies if path.startswith(RECORDS)}
    held = {*copies, *in_layer, *(citer for citer, path in citers.items() if path in copies and path not in strays)}
    put(served, writer, {**copies, **with_identity, **examples, **by_hand})
    assert held - in_layer <= withheld_from_external(served, every), "before the store derives them"
    settled(served, writer)
    # Where the store has the rows, a copy in the Records layer counts as unknown for what cites it too.
    known = {citer for citer, path in citers.items() if path in strays and "before the store" not in path}
    assert withheld_from_external(served, every) == held | known
    assert not any(downloads(served, path) for path in copies)
    digest = hashlib.sha256((served / log).read_bytes()).hexdigest()
    assert sensitivity_lineage.page_classes(served, log, digest) == (), "the log of the collection itself is no copy"
    reads_as_fresh(served)

    owner = sensitivity_lineage.figures(writer.connection)
    assert (owner["unreadable_labels"], owner["state"]) == (0, "settled")
    [reason] = sensitivity_lineage.explain(served, f"{PLACES[2]}/Walks backup.md")["reasons"]
    assert reason["because"] == "record_copy"


def test_a_page_that_a_collection_comes_to_keep_is_no_copy_any_longer(served, writer, monkeypatch):  # noqa: F811
    """Defect: a page derived before its collection was in the store stayed unknown for good."""
    restrict_external(served, HEALTH)
    identity, page = collection(writer, "Tides", sqlite_text(manifest_text()))
    walks, manifest = collection(writer, "Walks", log_manifest_text(), details=[])
    copy, log = f"{PLACES[0]}/Tides.md", manifest.replace("_collection", "Log")
    digest = hashlib.sha256((served / log).read_bytes()).hexdigest()
    commit(writer, {copy: (served / page).read_bytes(), OPEN: PLAIN})
    settled(served, writer)
    assert withheld_from_external(served, [page, copy, OPEN]) == set()
    with monkeypatch.context() as earlier:
        earlier.setattr(sensitivity_lineage, "_row_copies", lambda *given: {page, copy, log} & set(given[1]))
        with writer.handle.transaction() as tx:
            tx.executemany(f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)", [(page,), (copy,), (log,)])
        settle_lineage(served, writer)
        assert withheld_from_external(served, [page, copy, OPEN]) == {page, copy}
        assert sensitivity_lineage.page_classes(served, log, digest) == (sensitivity_classes.UNKNOWN,)
    with writer.handle.transaction() as tx:
        tx.executemany("DELETE FROM store_meta WHERE key = ?", [
            (sensitivity_lineage._LINKS_STAMP + collection_id,) for collection_id in (identity, walks)
        ])
    settle_lineage(served, writer)
    assert withheld_from_external(served, [page, copy, OPEN]) == set()
    assert sensitivity_lineage.page_classes(served, log, digest) == (), "no page of a log names its collection"


def test_a_page_with_a_row_of_a_later_collection_counts_as_a_copy_from_then_on(served, writer):  # noqa: F811
    """Defect: a log with the marks of rows lies in a folder whose collection comes to the store later. It names no
    collection, so what cites it was served until the log was saved again."""
    restrict_external(served, HEALTH)
    log = f"{RECORDS}/Walks/Earlier Log.md"
    commit(writer, {DIGEST: cites("Visit Digest", log.removesuffix(".md")), OPEN: PLAIN})
    put(served, writer, {log: note("title: Walks\ntype: note\n", f"### One\n{MARK}\n\n- Title: One\n")})
    settled(served, writer)
    assert withheld_from_external(served, [log, DIGEST, OPEN]) == {log}
    collection(writer, "Walks", manifest_text())
    settled(served, writer)
    assert withheld_from_external(served, [log, DIGEST, OPEN]) == {log, DIGEST}


@pytest.mark.parametrize("deleted", ["the page", "its folder"])
def test_a_page_deleted_before_a_migration_keeps_its_earlier_path(served, writer, deleted):  # noqa: F811
    """Defect: only the placement beside a page in the trash tells where it was. A migration read the text alone, so the
    page that cites the old path was served."""
    restrict_external(served, HEALTH)
    page = CLINIC if deleted == "the page" else CLINIC.replace("/Notes/", "/Notes/Spring/")
    commit(writer, {page: LABELLED, DIGEST: cites("Visit Digest", page.removesuffix(".md")), OPEN: PLAIN})
    settled(served, writer)
    if deleted == "the page":
        to_trash(served, writer, page)
    else:
        with request_scope(OWNER):
            commands.op_delete(served, page.rpartition("/")[0], confirm=True, force_orphan=True, recursive=True)
    settled(served, writer)
    with writer.handle.transaction() as tx:
        # A migration builds the store from the files, so it knows no name of a removed page.
        tx.execute(f"DELETE FROM {sensitivity_lineage.RETIRED}")
        sensitivity_lineage.rebuild(tx, served)
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}


@contextmanager
def opened(root):
    """The store at `root` as its service holds it."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), bound, False))
        try:
            yield bound
        finally:
            preview._BOUND.reset(token)


TRAINING, PUBLICATIONS = "9ba8d1cf-d1e7-4309-95ae-cb28d7a6eea8", "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31"


def layer_files(vault):  # noqa: F811
    """Each kind of file that a collection layer can hold beside the pages that the store keeps: whether a collection
    vouches for it, and one example or more. The next kind is one row."""
    training, publications = f"{RECORDS}/Health/X3", f"{RECORDS}/Publications"
    log, manifest, entry = ((vault / path).read_bytes() for path in (
        f"{training}/Training Log.md", f"{training}/_collection.md", f"{publications}/Entries/entry-0-0.md"))
    marked = note("title: Walks\ntype: note\n", f"### One\n<!-- exomem-record-id: {memory_refs.new_id()} -->\n")
    walks, tides, moved, harbour = (f"{RECORDS}/{name}" for name in ("Walks", "Tides", "X3 copy", "Harbour"))
    own = memory_refs.new_id()

    def in_files(identity, label="", text=manifest_text()):  # noqa: B008
        return text.replace(CID, identity).replace("\ntitle:", f"\n{label}title:", 1).encode()

    def row(identity):
        return note(f"type: record\ncollection_id: {identity}\nrecord_id: {memory_refs.new_id()}\nschema_version: 1\n"
                    "title: One\n")

    def held(identity):
        return note(f"type: held-record\ncollection_id: {identity}\nheld_id: {ROW_ID}\n", '```json\n{"title": "One"}\n```\n')

    def labelled(folder, label, identity=None):
        named = identity or memory_refs.new_id()
        return {f"{folder}/_collection.md": in_files(named, label), f"{folder}/Items/One.md": row(named)}

    return {
        "a collection in files with a page for each row": (True, {
            f"{walks}/_collection.md": in_files(own), f"{walks}/Items/One.md": row(own), f"{walks}/Items/2026/Two.md": row(own),
        }),
        "a collection in files with a log": (True, {
            f"{tides}/_collection.md": in_files(memory_refs.new_id(), text=log_manifest_text()), f"{tides}/Log.md": BY_HAND,
        }),
        "a renamed log beside its collection": (False, {f"{training}/Old Log.md": log}),
        "a renamed page of a row": (False, {f"{publications}/Entries/Entry backup.md": entry}),
        "a refused row": (False, {
            f"{training}/Held/{ROW_ID}.md": held(TRAINING), f"{walks}/Held/{ROW_ID}.md": held(own),
        }),
        "a copied folder of a collection": (False, {f"{moved}/_collection.md": manifest, f"{moved}/Training Log.md": log}),
        "a renamed log in a copied folder": (False, {f"{moved}/Old Log.md": log}),
        "a copied folder below a collection in files": (False, {
            f"{walks}/Items/X3/_collection.md": manifest, f"{walks}/Items/X3/Training Log.md": log,
        }),
        "a log beside a collection in files": (False, {
            f"{RECORDS}/dataset/Old Log.md": log, f"{RECORDS}/dataset/Walks.md": marked, f"{tides}/Old Log.md": log,
            f"{walks}/Items/Old Log.md": log,
        }),
        "a row of another collection": (False, {f"{walks}/Items/Other.md": row(memory_refs.new_id())}),
        "a note": (False, {
            f"{harbour}/Tides.md": BY_HAND, f"{walks}/Items/Tides.md": BY_HAND, f"{RECORDS}/Loose.md": PLAIN,
            "Knowledge Base/Planning/Harbour/Idea.md": PLAIN,
        }),
        "a manifest alone": (False, {f"{harbour}/_collection.md": manifest}),
        "a manifest that cannot be read": (False, {
            f"{RECORDS}/Broken/_collection.md": note("title: Broken\ntype: collection\n"), f"{RECORDS}/Broken/Log.md": BY_HAND,
        }),
        "a collection in files with the identity of one in the store": (False, labelled(f"{RECORDS}/Twin", "", PUBLICATIONS)),
        "a collection in files with a class": (False, labelled(f"{RECORDS}/Visits", f"{HEALTH}\n")),
        "a collection in files with a class that cannot be read": (False, labelled(
            f"{RECORDS}/Moods", "sensitivity: [no such class]\n")),
    }


def refused_to_the_owner(root, paths):
    """Those of `paths` that a decision withholds from the owner, each with the decisions: by the page, by its path alone, by
    the file, by bytes that the caller holds, and by a direct read."""
    rules, refused = policy.load(root), {}
    with request_scope(OWNER):
        for path in paths:
            levels = {
                "page": egress.path_levels(root, egress.release_basis(root), [path])[path],
                "path": egress.release_level_for_path_only(root, path),
                "file": egress.release_level_for_file(root, path),
                "bytes": egress._release_level_for_markdown_snapshot(
                    root, path, egress._page_bytes(root, path), principal=OWNER, purpose=None, policy=rules),
            }
            try:
                commands.op_get(root, path=path)
            except ValueError:
                levels["read"] = egress.DISCLOSURE_MIN
            if withheld := {name for name, level in levels.items() if level < egress.LEVEL_FULL}:
                refused[path] = withheld
    return refused


def test_an_update_serves_nothing_that_the_release_before_withheld(vault, monkeypatch):  # noqa: F811
    """Defect: a migration of the release before gave a file that the store does not own no item, so the file was withheld.
    The update derives it from its text, which served the text of rows from each file that only its place in a collection
    layer tells from a note.

    What the update serves and the release before did not: the pages of collections whose rows have no class, the files
    that a collection in files names as its own, and plain Markdown files outside those layers.

    The owner, from whom the policy withholds nothing, reads every file that it read before the update."""
    restrict_external(vault, HEALTH)
    entry = (vault / f"{RECORDS}/Publications/Entries/entry-0-0.md").read_bytes()
    marked = note("title: Walks\ntype: note\n", f"### One\n<!-- exomem-record-id: {ROW_ID} -->\n\n- Title: One\n")
    held = note(f"type: held-record\ncollection_id: {TRAINING}\nheld_id: {ROW_ID}\n")
    copies = {**copied("Entry backup", entry), **copied("Walks backup", marked), **copied("Refused row", held)}
    plain, labelled = "Reference/Harbour/Walk.md", "Reference/Harbour/Visit.md"
    citer = {DIGEST: cites("Visit Digest", labelled.removesuffix(".md")), SUMMARY: cites("Visit Summary", plain[:-3])}

    def write_files(files):
        for path, body in files.items():
            (vault / path).parent.mkdir(parents=True, exist_ok=True)
            (vault / path).write_bytes(body)

    write_files({**copies, **citer, plain: PLAIN, labelled: LABELLED})
    # The page of a container cites a copy, so the classes of the container and of the file inside it are unproven too.
    box = preserve.preserve_stream(vault, scope="Examples", category="Documents", filename="bundle.asice",
                                   stream=io.BytesIO(container_bytes([("appendix.pdf", b"fixture document")])))
    inside = box.document_container["payloads"][0]
    with (vault / box.sidecar_path).open("a") as page:
        page.write(f"\n## Relations\n\n- cites [[{PLACES[2]}/Entry backup]]\n")
    build_indexes(vault)
    kinds = layer_files(vault)

    def every():
        return sorted(path.relative_to(vault).as_posix() for path in vault.rglob("*.md")
                      if not any(part.startswith(".") for part in path.relative_to(vault).parts))

    with release_without_graphless_text(monkeypatch), monkeypatch.context() as before:
        before.setattr(rederive, "page_domain", lambda *_given: "SELECT path FROM store_pages")
        before.setattr(sensitivity_lineage, "_row_copies", lambda *_given: set())
        before.setattr(sensitivity_lineage, "_vouched", lambda _conn, _root, files: set(files))
        assert migrate_apply(vault) == 0
        with opened(vault) as bound:
            with request_scope(OWNER):
                for identity in (TRAINING, PUBLICATIONS):
                    [(page,)] = bound.connection.execute(
                        "SELECT manifest_path FROM collections WHERE collection_id = ?", (identity,),
                    ).fetchall()
                    text = (vault / page).read_text().replace("\ntitle:", f"\n{HEALTH}\ntitle:", 1)
                    guards = bound.inspect_collection(identity)["lifecycle_guards"]
                    bound.revise_collection(identity, manifest_text=text, why="floor", **guards)
            settled(vault, bound)
            for _, files in kinds.values():
                write_files(files)
            withheld = withheld_from_external(vault, every())
    assert withheld >= {plain, labelled, *(path for path in every() if path.startswith((RECORDS, "Knowledge Base/Planning")))}

    with opened(vault) as bound:
        refresh(bound, *(path for _, files in kinds.values() for path in files))
        assert finish_upgrade(vault, bound) == 0
        after = withheld_from_external(vault, every())
        released = withheld - after
        assert {kind: released & files.keys() for kind, (_, files) in kinds.items()} == {
            kind: set(files) if vouched else set() for kind, (vouched, files) in kinds.items()
        }
        assert released.difference(*(files for _, files in kinds.values())) == {
            plain, f"{RECORDS}/dataset/_collection.md", "Knowledge Base/Planning/Work/_collection.md",
            f"{RECORDS}/Work/_collection.md", f"{RECORDS}/Work/Items/Original.md",
        }
        assert {DIGEST, labelled, *copies} <= after
        assert not any(downloads(vault, path) for path in after)
        placed = [path for _, files in kinds.values() for path in files]
        # The release before refused these two as well: they lie where a collection of the store writes its own pages.
        assert refused_to_the_owner(vault, [*placed, *copies, *citer, plain, labelled]) == dict.fromkeys(
            (f"{RECORDS}/Publications/Entries/Entry backup.md", f"{RECORDS}/Health/X3/Held/{ROW_ID}.md"),
            {"page", "path", "file", "bytes", "read"},
        )
        assert {box.sidecar_path, f"{inside}.md"} <= after and not downloads(vault, inside)
        assert refused_to_the_owner(vault, [box.sidecar_path, f"{inside}.md"]) == {}
        with request_scope(OWNER):
            assert egress.release_level_for_file(vault, inside) == egress.LEVEL_FULL
        reads_as_fresh(vault)


CLASS_SCOPE, SECOND, PLACE, OTHER, OWN_RULE = (f"01ARZ3NDEKTSV4RRFFQ69G5F{end}" for end in ("AV", "AZ", "AW", "AX", "B1"))
SAYS = "constraint: Leave out every figure.\n"
CLASS_FILE = {"scopes/secret.yaml": f"governance_version: 1\nid: {CLASS_SCOPE}\nname: Secret\n{HEALTH}\n{SAYS}"}


def rule(scope, audience="owner", identity=OWN_RULE, ceiling=0, more=""):
    return (f'governance_version: 1\nid: {identity}\nscope_ids: ["{scope}"]\naudience: {audience}\n'
            f"{more}ceiling: {ceiling}\n")


def scope_text(identity, selector, more=""):
    return f"governance_version: 1\nid: {identity}\nname: Fixture\n{selector}\n{more}"


def write_policy(root, documents):
    for path, text in documents.items():
        target = policy.governance_root(root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    assert not policy.load(root).blocked


def unproven_files(root, bound):
    """A copy of a row's page in each place, one of them with a tag, an image that a copy embeds, and an ordinary page."""
    collection(bound, "Visits", manifest_text())
    row = note(f"type: record\ncollection_id: {CID}\nrecord_id: {ROW_ID}\nschema_version: 1\ntitle: One\ntags: [harbour]\n")
    record_file(root, bound, CHART)
    files = copied("Visit One", row)
    files[f"{PLACES[2]}/Visit chart.md"] = row + f"\n{EMBEDS}".encode()
    put(root, bound, {**files, OPEN: PLAIN})
    settled(root, bound)
    for path, body in {**files, OPEN: PLAIN}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(body)
    return files


def test_a_rule_for_the_owner_holds_a_file_whose_classes_are_unproven(served, writer):  # noqa: F811
    """Defect: the file was in no scope at all for the owner, so a rule on its path or tag lost its hold. A class scope that
    no rule for the owner names takes nothing from the owner, also when its constraint differs from another scope's."""
    paths = 'paths: ["_trash/**", "Notes/**"]'
    scopes = {**CLASS_FILE, "scopes/place.yaml": scope_text(PLACE, paths, SAYS.replace("figure", "name")),
              "scopes/second.yaml": scope_text(SECOND, HEALTH.replace("health", "financial"))}
    write_policy(served, scopes)
    copies = unproven_files(served, writer)
    placed = {path for path in copies if path.startswith((PLACES[0], PLACES[2]))}
    every = {"page", "path", "file", "bytes", "read"}

    def refused():
        found = refused_to_the_owner(served, [*copies, OPEN])
        with request_scope(OWNER):
            levels = {"path": egress.release_level_for_path_only(served, CHART), "file": egress.release_level_for_file(served, CHART)}
        return found, {name for name, level in levels.items() if level < egress.LEVEL_FULL}

    assert refused() == ({}, set())
    for scope, files in ((PLACE, {*placed, OPEN}), (CLASS_SCOPE, set(copies)), (SECOND, set(copies))):
        write_policy(served, {"rules/own.yaml": rule(scope)})
        assert refused() == (dict.fromkeys(files, every), {"path", "file"}), scope
    write_policy(served, {"rules/own.yaml": rule(CLASS_SCOPE, more="options: {suspended: true}\n")})
    assert refused() == ({}, set())
    # A tag stands in the file, so a decision that knows only the path is closed under a scope on it, as for every file.
    write_policy(served, {"scopes/place.yaml": scope_text(PLACE, "tags: [harbour]"), "rules/own.yaml": rule(PLACE)})
    found, _ = refused()
    assert {path for path, names in found.items() if names == every} == set(copies)


@pytest.mark.parametrize("tag_file", ["scopes/a-tag.yaml", "scopes/z-tag.yaml"])
def test_a_file_whose_classes_are_unproven_stays_with_an_owner_whom_no_rule_names(served, writer, tag_file):  # noqa: F811
    """Defect: a page with a broken header under a tag scope, and a page under two scopes of which one has a constraint,
    left the owner although no rule names the owner, the first one only when the file of the tag scope sorted before the
    file of the class scope. A rule for the owner, on any scope, closes what cannot be placed."""
    elsewhere = f"{PLACES[1]}/Elsewhere.md"
    write_policy(served, {**CLASS_FILE, tag_file: scope_text(SECOND, "tags: [harbour]"),
                          "scopes/place.yaml": scope_text(PLACE, 'paths: ["Notes/**"]', SAYS)})
    copies = unproven_files(served, writer)
    broken = f"{PLACES[2]}/Header.md"
    put(served, writer, {broken: b"---\ntitle: [Header\ntype: note\n---\n\nWords.\n"})
    (served / broken).write_bytes(b"---\ntitle: [Header\ntype: note\n---\n\nWords.\n")
    settled(served, writer)

    def binds():
        """The files that the owner can bind as a Source of a row."""
        with request_scope(OWNER):
            operation = OperationAuthorization(served, writer.connection, mutation=False)
            return {path for path in copies if operation.allows_file(path)}

    assert refused_to_the_owner(served, copies) == {}
    assert "page" not in refused_to_the_owner(served, [broken]).get(broken, set())
    assert binds() == set(copies)
    write_policy(served, {"scopes/other.yaml": scope_text(OTHER, f'paths: ["{elsewhere}"]'), "rules/own.yaml": rule(OTHER)})
    assert "page" in refused_to_the_owner(served, [broken])[broken]
    policy.governance_root(served).joinpath(tag_file).unlink()
    assert (refused_to_the_owner(served, copies), binds()) == ({}, set(copies))
    write_policy(served, {"rules/own.yaml": rule(PLACE)})
    assert binds() == {path for path in copies if not path.startswith(PLACES[2])}
    write_policy(served, {"rules/own.yaml": rule(CLASS_SCOPE)})
    assert binds() == set()


def test_a_rule_for_the_owner_holds_a_row_of_a_labelled_copy_of_record_text(served, writer):  # noqa: F811
    """Defect: the copy counts as unknown beside its label, and the owner's read of a row from it then dropped the label too,
    so the owner's rule on that class lost its hold on the row."""
    source, title = "Knowledge Base/Sources/Walk copy.md", "Clinic follow-up"
    write_policy(served, CLASS_FILE)
    commit(writer, {source: note(f"title: Walk copy\ntype: source\nexomem_id: {memory_refs.new_id()}\n{HEALTH}\n", f"## Walk\n{MARK}\n")})
    settled(served, writer)

    def read():
        with request_scope(OWNER):
            return title in str(commands.op_record_memory(served, action="query", collection=CID))

    with request_scope(OWNER):
        writer.append_record(CID, item={"title": title}, item_key=ROW_ID, sources=(source,), why="fixture")
    settled(served, writer)
    assert read()
    write_policy(served, {"rules/own.yaml": rule(CLASS_SCOPE)})
    assert not read()


def test_a_change_of_the_policy_counts_a_file_whose_classes_are_unproven(served, writer):  # noqa: F811
    """Defect: one such file stopped every change that adds or changes a class scope. Without the class scope the external
    reader gets the file, so adding the scope narrows, and removing it widens, also when no rule names the scope.

    Defect: the file is withheld before and after a change of the scope's rule, so removing the rule was reported as
    a narrowing, although it opens the file as soon as its classes are known."""
    copies = unproven_files(served, writer)
    write_policy(served, {"scopes/other.yaml": scope_text(PLACE, 'paths: ["Reference/None.md"]')})

    def levels():
        with request_scope(EXTERNAL):
            return {egress.release_level_for_file(served, path) for path in (*copies, CHART)}

    def change(documents=None):
        with request_scope(OWNER), reserved_paths._owner_authority_scope("govern_memory"):
            if documents is None:
                return op_govern_memory(served, operation="undo", principal=OWNER)["direction"]
            asked = op_govern_memory(served, operation="propose", intent="Withhold", documents=documents, principal=OWNER)
            op_govern_memory(served, operation="commit", proposal_id=asked["proposal_id"], principal=OWNER)
            return asked["consequences"]["direction"], asked["consequences"]["widened"]

    # A scope with a constraint gives a file new terms at the same level, which counts as a widening for every file.
    plain = {"scopes/secret.yaml": scope_text(CLASS_SCOPE, HEALTH)}
    external = {"rules/external.yaml": rule(CLASS_SCOPE, "external")}
    assert levels() == {egress.LEVEL_FULL}
    assert change(plain) == ("narrowing", 0)
    assert levels() == {egress.DISCLOSURE_MIN}
    assert change(external)[0] == "narrowing"
    # Without its rule the scope withholds the files only until their classes are known.
    assert (change(), levels()) == ("widening", {egress.DISCLOSURE_MIN})
    assert (change(), levels()) == ("widening", {egress.LEVEL_FULL})
    assert (change({**plain, **external})[0], levels()) == ("narrowing", {egress.DISCLOSURE_MIN})
    assert (change(), levels()) == ("widening", {egress.LEVEL_FULL})


def test_a_path_rule_counts_a_file_whose_classes_are_unproven(served, writer):  # noqa: F811
    """Defect: beside a class scope that no rule names, a file with unproven classes counted under no scope of its own, so
    a rule that opened its folder was reported as a narrowing of no file."""
    write_policy(served, {"scopes/secret.yaml": scope_text(CLASS_SCOPE, HEALTH),
                          "scopes/place.yaml": scope_text(PLACE, 'paths: ["Notes/**"]'),
                          "rules/place.yaml": rule(PLACE, "external")})
    covered = [path for path in unproven_files(served, writer) if path.startswith(PLACES[2])]
    with request_scope(OWNER), reserved_paths._owner_authority_scope("govern_memory"):
        asked = op_govern_memory(served, operation="propose", intent="Open", principal=OWNER,
                                 documents={"rules/place.yaml": rule(PLACE, "external", ceiling=6)})
    assert asked["consequences"]["direction"] == "widening"
    assert asked["consequences"]["widened"] >= len(covered) > 0


def test_a_page_with_a_broken_header_counts_in_each_scope_that_it_can_be_in(served, writer):  # noqa: F811
    """Its tags are unknown, so a tag scope can not place it. That refuses no change, and it hides no opening of the page."""
    only_markdown = 'tags: [harbour]\nexclude:\n  paths: ["**/*.png", "**/*.csv", "**/*.pdf", "**/*.jpg", "**/*.bin", "**/*.yaml"]'
    write_policy(served, {"scopes/secret.yaml": scope_text(CLASS_SCOPE, HEALTH),
                          "scopes/tag.yaml": scope_text(SECOND, only_markdown),
                          "scopes/place.yaml": scope_text(PLACE, 'paths: ["Notes/Sealed/**"]'),
                          "rules/place.yaml": rule(PLACE, "external")})
    put(served, writer, {"Knowledge Base/Notes/Sealed/Header.md": b"---\ntitle: [Header\ntype: note\n---\n\nWords.\n"})
    settled(served, writer)

    def direction(**documents):
        named = {f"{folder}/{name}.yaml": text for folder, files in documents.items() for name, text in files.items()}
        with request_scope(OWNER), reserved_paths._owner_authority_scope("govern_memory"):
            asked = op_govern_memory(served, operation="propose", intent="Change", principal=OWNER, documents=named)
        return asked["consequences"]["direction"], asked["consequences"]["widened"]

    assert direction(rules={"place": rule(PLACE, "external", ceiling=6)}) == ("widening", 1)
    second = rule(SECOND, "external", identity="01ARZ3NDEKTSV4RRFFQ69G5FC9")
    assert direction(rules={"tag": second}) == ("narrowing", 0)
    assert direction(scopes={"place": scope_text(PLACE, 'paths: ["Notes/Elsewhere/**"]')}) == ("widening", 1)


def test_a_grant_for_a_file_whose_classes_are_unproven_names_the_scopes_that_the_read_uses(served, writer, monkeypatch):  # noqa: F811
    """A session grant holds only for the exact scopes of a read, so it names the class scope of the owner's rule and not
    each class scope of the policy. A purpose that lifts nothing for the file is no widening."""
    write_policy(served, {**CLASS_FILE, "scopes/second.yaml": scope_text(SECOND, HEALTH.replace("health", "financial")),
                          "rules/own.yaml": rule(SECOND)})
    [copy, *_] = unproven_files(served, writer)
    [bound_to] = tool._resolved_membership_manifest(served, policy.load(served), [copy])
    assert bound_to["scope_ids"] == [SECOND]

    def level():
        with request_scope(OWNER):
            return egress.release_level_for(served, copy, record=False, policy=policy.load(served))

    assert level() == egress.DISCLOSURE_MIN
    grant = policy.StandingGrant("grant", "authorization-session", tuple(bound_to["scope_ids"]), "owner", egress.LEVEL_FULL)
    monkeypatch.setattr(egress, "_active_grants_for_snapshot", lambda *_given, scope_ids, **_named: (
        [grant] if sorted(scope_ids) == bound_to["scope_ids"] else [], "session"))
    assert level() == egress.LEVEL_FULL
    assert tool._purpose_direction(served, audience="owner", before_purpose=None, after_purpose="billing") == "narrowing"
