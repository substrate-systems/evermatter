"""A page that is saved and not yet indexed names in a restricted read, and leaves on its removal, exactly what
indexing would have stored for it, so no page that cites it is served in the meantime.

OpenSpec derive-sensitivity-lineage, "A filtering read serves only proven lineage". The policy is the one of
`test_sensitivity_lineage.py`: it withholds `sensitivity: ["health"]` from the external caller.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import (
    CLINIC,
    DIGEST,
    HEALTH,
    LABELLED,
    OPEN,
    REVIEW,
    SUMMARY,
    UNLABELLED,
    back_off,
    cites,
    classes,
    delete,
    note,
    reads_as_fresh,
    retry_now,
    settle_lineage,
    withheld_from_external,
)
from test_vault_store_migration import build_indexes, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, epistemic_graph, memory_refs, semantic_units, sensitivity_classes, trash_metadata
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(120)

VIDEO = "Knowledge Base/Evidence/Video/clip.mp4"
FRAME = f"{VIDEO}.frames/scene-001.jpg.md"
PLAIN = note("title: Harbour Walk\ntype: note\n", "The walk went smoothly.\n")


@contextmanager
def not_indexed(monkeypatch):
    """Saves in this block stay in the derivation queue."""
    with monkeypatch.context() as paused:
        paused.setattr(derivation, "committed", lambda *_arguments: None)
        yield


#: Every kind of reference that a page can state. The frontmatter opens a code fence that only a reader of the whole
#: file takes to reach the text below.
EVERY_KIND = f"""---
title: Every Kind
type: source
exomem_id: {{identity}}
description: |
  A fence that nothing closes:
  ```
sources: ["[[Notes/Field Source]]"]
superseded_by: ["[[Notes/Field Successor]]"]
related: ["[[Notes/Field Related]]"]
parent_media: {VIDEO}
moved_from:
- path: Knowledge Base/Notes/Earlier Place.md
reclassified_from: Knowledge Base/Notes/First Place.md
---

See [[Notes/Plain Link]] and ![[Scans/chart.png]].

{{comment}}- [decision] The short route stays, as [[Notes/Observation Link]] says. #harbour
- derived_from: [[Notes/Bullet Colon]]
- derived_from [[Notes/Bullet Bare]]

```text
- derived_from: [[Notes/In Code]]
```

## Finding
- relations: derived_from: [[Notes/Block First|the source]], supports: [[Notes/Block Support]], cites: Notes/Block Plain
- category: decision

The finding.

### Deeper
- relations: duplicates: [[Notes/Block Twin]]

More of it.

## Nothing below
- relations: derived_from: [[Notes/Block Empty]]

## Relations

- cites [[Notes/Listed]]
- duplicates [[Notes/Listed Twin]]
- derived-from [[Notes/Listed Malformed]]
- unlisted_label [[Notes/Listed Unknown]]
"""
FORWARD = {"field source", "bullet colon", "bullet bare", "block first", "block plain", "block twin", "listed",
           "listed twin"}
REVERSE = {"field successor", "block twin", "listed twin"}


#: An attribution comment, which is no part of a note's text. A capture's text holds it as its author wrote it.
COMMENT = "<!-- exomem-origin:v9\n```\n-->\n\n"


#: What a writer of records leaves above each block of a log.
MARKED = f"<!-- exomem-record-id: {memory_refs.new_id()} -->\n\n"
EVERY_NOTE = "Knowledge Base/Notes/Every Kind.md"
TRASHED = "Knowledge Base/_trash/2026-12-01/Every Kind.md"


@pytest.mark.parametrize(("path", "comment", "newline", "placement"), [
    (EVERY_NOTE, COMMENT, "\n", None), (FRAME, "", "\r\n", None), (EVERY_NOTE, MARKED, "\n", None),
    (TRASHED, "", "\n", TRASHED), (TRASHED, MARKED, "\n", TRASHED.rpartition("/")[0]),
], ids=["a note", "a frame of a video", "a copy of record text", "a deleted page", "a copy in a deleted folder"])
def test_a_page_states_the_same_before_and_after_it_is_indexed(
    stored, writer, monkeypatch, path, comment, newline, placement,  # noqa: F811
):
    """Defects: a restricted read parses a waiting page by its own rules, so each kind of reference that those rules
    miss serves the pages that cite it until it is indexed. The path that a page in the trash was deleted from, which
    only its placement tells, was one of them."""
    restrict_external(stored, HEALTH)
    body = EVERY_KIND.format(identity=memory_refs.new_id(), comment=comment).replace("\n", newline).encode()
    if placement is not None:
        left = f"Knowledge Base/Notes/Deleted From{path.removeprefix(placement) if placement != path else '.md'}"
        (stored / placement).parent.mkdir(parents=True, exist_ok=True)
        (stored / f"{placement}{trash_metadata.METADATA_SUFFIX}").write_text(json.dumps(
            {"original_path": "Knowledge Base/Notes/Deleted From" + ("" if placement != path else ".md")},
        ))
    conn = writer.connection
    with not_indexed(monkeypatch):
        commit(writer, {path: body})
        _, _, pending, stated, rules = sensitivity_lineage._overlay_seeds(conn, stored, removals=True)
    waiting, (names, own, copied) = pending[path], stated[path]
    claims = {
        **sensitivity_lineage._authored_claims(path, waiting, rules),
        **sensitivity_lineage._stored_relation_claims(conn, rules, [path])[path],
    }
    links = {key for target in waiting.links for key in epistemic_graph.dependency_lookup_keys(target)}

    derivation.drain(stored, writer)
    item = conn.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (path,)).fetchone()[0]
    assert names == {key for (key,) in conn.execute(
        "SELECT lookup_key FROM sensitivity_names WHERE item_id = ?", (item,),
    )}
    assert own == {cls for (cls,) in conn.execute(
        "SELECT class FROM sensitivity_support WHERE item_id = ? AND basis = 'own'", (item,),
    )} == ({sensitivity_classes.UNKNOWN} if comment == MARKED else set())
    assert set(claims) == {(key, reverse) for key, reverse in conn.execute(
        "SELECT lookup_key, reverse FROM sensitivity_claims WHERE stater = ?", (item,),
    ) if not key.startswith((sensitivity_lineage.TEXT_KEY, sensitivity_lineage.COPY_KEY))}
    if placement is None:
        assert links == {key for (key,) in conn.execute(
            "SELECT lookup_key FROM graph_dependencies d WHERE source_path = ? AND "
            + epistemic_graph.outside_frontmatter_sql(conn, "d"), (path,),
        )}
    else:
        assert sensitivity_lineage.PATH_KEY + path in names and copied == (comment == MARKED)
        assert left.removeprefix("Knowledge Base/").removesuffix(".md").casefold() in names

    # The two routes agree on what the page states, not on an empty reading.
    in_notes = [(key.removeprefix("notes/"), reverse) for key, reverse in claims if key.startswith("notes/")]
    assert {key for key, reverse in in_notes if not reverse} == FORWARD
    assert {key for key, reverse in in_notes if reverse} == REVERSE
    assert any("clip.mp4" in key for key, _ in claims) == (path == FRAME)
    assert {"notes/earlier place", "notes/first place", "every kind"} <= names
    assert {"notes/plain link", "scans/chart.png", "notes/observation link", "notes/block plain"} <= links
    assert not [key for key in {*links, *(key for key, _ in claims)} if "in code" in key]


SAVED = "title: Visit Summary\ntype: note\n"
UNINDEXED = {
    "a relation in a semantic block":
        note(SAVED, "## Finding\n- relations: derived_from: [[Notes/Clinic Visit]]\n\nThe visit went smoothly.\n"),
    "a relation below a fence in the frontmatter":
        note(SAVED + "description: |\n  An open fence:\n  ```\n",
             "The visit went smoothly.\n\n## Relations\n\n- derived_from [[Notes/Clinic Visit]]\n"),
    "a relation below a fence in an attribution comment":
        note(SAVED, f"The visit went smoothly.\n\n{COMMENT}## Relations\n\n- derived_from [[Notes/Clinic Visit]]\n"),
}


def served_to_external(root, paths):
    """What the caller gets through the product: the paths that a search returns, and those that a read opens."""
    with request_scope(EXTERNAL):
        hits = commands.op_find(root, query="smoothly", mode="keyword", scope="kb-only", graph=False, limit=50)
        opened = set()
        for path in paths:
            try:
                commands.op_get(root, path=path)
            except ValueError:
                continue
            opened.add(path)
    found = {hit["path"] for hit in (hits["hits"] if isinstance(hits, dict) else hits)}
    return found & set(paths), opened


@pytest.mark.parametrize(("body", "another_save_waits"), [
    *((body, False) for body in UNINDEXED.values()), (UNINDEXED["a relation in a semantic block"], True),
], ids=[*UNINDEXED, "a relation in a semantic block, while another save waits"])
def test_an_unindexed_page_and_its_citer_stay_withheld_also_when_it_is_deleted_first(
    served, writer, monkeypatch, body, another_save_waits,  # noqa: F811
):
    """Defect: a page gains a citation of a health page and is not indexed yet. The page that cites it is served, and
    after a delete of the unindexed page it is served for good."""
    restrict_external(served, HEALTH)
    citer = cites("Visit Digest", "Visit Summary") + b"The digest went smoothly.\n"
    commit(writer, {CLINIC: LABELLED, SUMMARY: note(SAVED), DIGEST: citer, OPEN: PLAIN, REVIEW: PLAIN})
    settle_lineage(served, writer)
    asked = [SUMMARY, DIGEST, OPEN]
    assert withheld_from_external(served, asked) == set()

    with not_indexed(monkeypatch):
        commit(writer, {SUMMARY: body})
        if another_save_waits:
            commit(writer, {REVIEW: PLAIN + b"Edited.\n"})
            back_off(writer, REVIEW)
        assert served_to_external(served, asked) == ({OPEN}, {OPEN})
        assert withheld_from_external(served, asked) == {SUMMARY, DIGEST}
        delete(writer, SUMMARY)
        assert served_to_external(served, [DIGEST, OPEN]) == ({OPEN}, {OPEN})
        assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}

    for _ in range(2 if another_save_waits else 1):
        derivation.drain(served, writer)
        settle_lineage(served, writer)
        assert classes(served, DIGEST) == ("health",)
        assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
        retry_now(writer, REVIEW)
    reads_as_fresh(served)


def test_a_read_parses_a_waiting_page_once(stored, writer, monkeypatch):  # noqa: F811
    """Defect: each filtering read parsed every page that waits. A page that changes again is parsed again, and nothing
    is kept of a page that waits no longer."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: PLAIN, DIGEST: PLAIN, OPEN: cites("Open", "Notes/Visit Digest")})
    settle_lineage(stored, writer)
    parsed, parse = [], sensitivity_lineage._overlay_parse
    monkeypatch.setattr(sensitivity_lineage, "_overlay_parse", lambda *page: (parsed.append(page[0]), parse(*page))[1])

    def withheld():
        """The pages that a read withholds, and those that it parsed for that."""
        parsed.clear()
        return withheld_from_external(stored, [SUMMARY, DIGEST, OPEN]), sorted(parsed)

    with not_indexed(monkeypatch):
        commit(writer, {SUMMARY: cites("Visit Summary", "Clinic Visit"), DIGEST: PLAIN + b"Edited.\n"})
        assert withheld() == ({SUMMARY, DIGEST}, [DIGEST, SUMMARY])
        assert withheld() == ({SUMMARY, DIGEST}, [])
        commit(writer, {DIGEST: cites("Visit Digest", "Clinic Visit")})
        assert withheld() == ({SUMMARY, DIGEST, OPEN}, [DIGEST])
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert withheld() == ({SUMMARY, DIGEST, OPEN}, [])
    assert not derivation._PARSED[sensitivity_lineage._PARSE_KIND]


def test_an_unindexed_page_keeps_its_new_label_on_the_path_that_it_left(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a page is labelled and moved before it is indexed. A page that cites it by its earlier path is served,
    and after a delete of the moved page it is served for good."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: UNLABELLED, SUMMARY: cites("Visit Summary", "Notes/Clinic Visit"), OPEN: PLAIN})
    settle_lineage(stored, writer)
    moved = "Knowledge Base/Archive/spring.md"
    labelled = note(f"title: Clinic Visit\ntype: note\nsensitivity: [health]\nmoved_from:\n- path: {CLINIC}\n")
    with not_indexed(monkeypatch):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "move", moves=(write.PageMove(CLINIC, moved, body=labelled),),
        ))
        assert withheld_from_external(stored, [moved, SUMMARY, OPEN]) == {moved, SUMMARY}
        delete(writer, moved)
        assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert classes(stored, SUMMARY) == ("health",)
    assert withheld_from_external(stored, [SUMMARY, OPEN]) == {SUMMARY}
    reads_as_fresh(stored)


def test_a_body_that_cannot_be_parsed_withholds_its_page_and_citers_and_fails_no_read(
    stored, writer, monkeypatch,  # noqa: F811
):
    """A page that breaks the parser stays in the queue for as long as it does. A read through the same parser must
    answer all the same, and must not take the page for one that cites nothing."""
    restrict_external(stored, HEALTH)
    commit(writer, {SUMMARY: note(SAVED), DIGEST: cites("Visit Digest", "Visit Summary"), OPEN: PLAIN})
    settle_lineage(stored, writer)
    scan = semantic_units.scan_semantic_units

    def broken(markdown, *, path="", **options):
        if path == SUMMARY:
            raise ValueError("the parser has a fault")
        return scan(markdown, path=path, **options)

    monkeypatch.setattr(semantic_units, "scan_semantic_units", broken)
    with not_indexed(monkeypatch):
        commit(writer, {SUMMARY: note(SAVED, "A body that the parser cannot read.\n")})
    back_off(writer, SUMMARY)
    assert withheld_from_external(stored, [SUMMARY, DIGEST, OPEN]) == {SUMMARY, DIGEST}

    delete(writer, SUMMARY)
    derivation.drain(stored, writer)
    settle_lineage(stored, writer)
    assert classes(stored, DIGEST) == (sensitivity_classes.UNKNOWN,)
    # The owner can assess what the removed page left; its label was not the cause.
    assert writer.connection.execute("SELECT label FROM sensitivity_removals WHERE unresolved").fetchall() == [(None,)]
    assert withheld_from_external(stored, [DIGEST, OPEN]) == {DIGEST}
