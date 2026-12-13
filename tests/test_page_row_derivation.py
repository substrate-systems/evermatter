"""The lexical and graph per-page row builders derive from bytes, with no read of the page on disk.

OpenSpec make-vault-store-canonical D2, task 2.1. A store-mode commit derives rows for bytes that
no file holds yet, so `page_rows` and `page_graph_rows` take the bytes. `dependent_paths` finds the
pages whose links a new, removed or renamed page re-resolves.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    commands,
    entity_recurrence,
    entity_types,
    epistemic_graph,
    find_corpus,
    lexstore,
    name_mentions,
    relation_registry,
    semantic_index,
    vault,
)
from evermatter.vault import WikilinkResolver
from evermatter.vault_store import name_mention_pass

ALPHA = "Knowledge Base/Notes/alpha.md"
BETA = "Knowledge Base/Notes/beta.md"
GAMMA = "Knowledge Base/Notes/gamma.md"
FRESH = "Knowledge Base/Notes/fresh.md"
HARBOUR = "Knowledge Base/Notes/harbour-2026.md"
BYSTANDER = "Knowledge Base/Notes/bystander.md"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _page(title: str, observation: str, link: str) -> bytes:
    return (
        f"---\ntype: insight\ntitle: {title}\nupdated: 2026-07-15\n---\n# {title}\n\n"
        f"## Observations\n- [config] {observation} ^obs\n\n"
        f"## Relations\n- depends_on [[{link}]]\n- supports [[{link}#^obs]]\n\n"
        f"See [[{link}]].\n"
    ).encode()


def test_rows_derive_from_the_given_bytes_not_from_the_page_on_disk(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(root, GAMMA, "---\ntitle: Gamma\n---\n# Gamma\n")
    # The disk copy names one title, one unit and one link ...
    _write(root, ALPHA, _page("Disk Alpha", "disk observation", "Gamma").decode())
    # ... and the bytes that the rows derive from name others. FRESH has no file at all, and
    # neither has the page BETA that they link to: the injected answers stand for the store.
    given = _page("Given Alpha", "given observation", "Beta")
    unit_in_the_store = f"unit:in-the-store-{BETA}"

    def target_exists(target_rel: str) -> bool:
        return target_rel == BETA

    def landing(canonical: str, fragment: str) -> tuple[str, str, dict[str, str]]:
        assert canonical == BETA.removesuffix(".md")
        page_key = f"file:{BETA}"
        if not fragment:
            return page_key, page_key, {}
        return unit_in_the_store, page_key, {
            "target_fragment": fragment,
            "fragment_resolution": "unit",
        }

    resolver = WikilinkResolver.from_entries(
        root, [(ALPHA, "Alpha"), (BETA, "Beta"), (GAMMA, "Gamma"), (FRESH, "Fresh")]
    )
    type_basis = epistemic_graph.producer_type_basis(root)

    for rel in (ALPHA, FRESH):
        page = find_corpus.parse_page(root / rel, 0.0, root, content=given, resolved_relative=rel)
        state = semantic_index.current_parent_index_state(root, rel, source=given.decode())
        lexical = lexstore.page_rows(
            root, rel, given, page=page, state=state, mtime_ns=7, in_kb=True, in_vault=True
        )
        graph = epistemic_graph.page_graph_rows(
            root,
            rel,
            given,
            page=page,
            state=state,
            resolver=resolver,
            type_basis=type_basis,
            target_exists=target_exists,
            landing=landing,
        )

        catalogue = sqlite3.connect(":memory:")
        lexstore.create_catalogue_schema(catalogue)
        lexstore.write_page_rows(catalogue, lexical)
        assert catalogue.execute(
            "SELECT path, title, mtime_ns, content_hash FROM pages"
        ).fetchall() == [(rel, "Given Alpha", 7, hashlib.sha256(given).hexdigest())]
        units = [row[0] for row in catalogue.execute("SELECT content FROM semantic_units")]
        assert "given observation" in units
        assert not any("disk" in unit for unit in units)

        rows = sqlite3.connect(":memory:")
        epistemic_graph.create_row_schema(rows, publication=False)
        epistemic_graph.write_page_graph_rows(
            rows, graph, epistemic_graph.graph_registry_stamps(root)
        )
        assert rows.execute(
            "SELECT title, source_hash FROM graph_nodes WHERE kind = 'file'"
        ).fetchall() == [("Given Alpha", vault.content_hash(given.decode()))]
        assert rows.execute(
            "SELECT DISTINCT raw_target FROM graph_dependencies ORDER BY raw_target"
        ).fetchall() == [("Beta",), ("Beta#^obs",)]
        assert rows.execute(
            "SELECT DISTINCT raw_target, body_link FROM graph_dependencies ORDER BY raw_target"
        ).fetchall() == [("Beta", 1), ("Beta#^obs", 0)]
        assert {json.loads(raw)["raw_target"] for (raw,) in rows.execute(
            "SELECT metadata FROM graph_edges WHERE origin = 'markdown_relation'"
        )} == {"Beta", "Beta#^obs"}
        # The page and the unit that the links name are in the store only: both resolve.
        edges = {
            relation: (dst_key, target_kind, json.loads(metadata).get("fragment_resolution"))
            for relation, dst_key, target_kind, metadata in rows.execute(
                "SELECT relation_type, dst_key, resolver_target_kind, metadata FROM graph_edges "
                "WHERE origin = 'markdown_relation'"
            )
        }
        assert edges == {
            "depends_on": (f"file:{BETA}", "file", None),
            "supports": (unit_in_the_store, "file", "unit"),
        }
        assert rows.execute(
            "SELECT source_path, raw_target, target_path, dst_key FROM graph_unit_links"
        ).fetchall() == [(rel, "Beta#^obs", BETA, unit_in_the_store)]


def test_dependent_paths_name_the_pages_whose_links_a_title_re_resolves(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    linkers = [
        ("Knowledge Base/Notes/linker-one.md", "Met [[Harbour Notes]]."),
        ("Knowledge Base/Notes/linker-two.md", "Also [[Harbour Notes]]."),
    ]
    for rel, sentence in linkers:
        _write(root, rel, f"---\ntype: insight\n---\n# Linker\n\n{sentence}\n")
    _write(root, BYSTANDER, "---\ntype: insight\n---\n# Bystander\n\nNo links.\n")
    titled = [(rel, "Linker") for rel, _sentence in linkers] + [(BYSTANDER, "Bystander")]
    holding_the_page = WikilinkResolver.from_entries(root, [*titled, (HARBOUR, "Harbour Notes")])
    expected = {rel for rel, _sentence in linkers}

    index = epistemic_graph.EpistemicGraphIndex(root)
    index.rebuild_all()

    def dependents_of_the_page() -> set[str]:
        connection = sqlite3.connect(index.path)
        try:
            return epistemic_graph.dependent_paths(connection, {HARBOUR}, [holding_the_page])
        finally:
            connection.close()

    # A new page whose title the others link to: its stem names none of them, only its title does.
    assert dependents_of_the_page() == expected

    # Index the page, then delete it: the linkers' links resolve to nothing again. The resolver of
    # the state that held the page still names its title, so the same pages come back.
    _write(root, HARBOUR, "---\ntype: insight\ntitle: Harbour Notes\n---\n# Harbour Notes\n")
    index.rebuild_all()
    (root / HARBOUR).unlink()
    index.rebuild_all()
    assert dependents_of_the_page() == expected


def test_lexical_candidates_hold_terms_the_search_tokenizer_discards(tmp_path: Path) -> None:
    catalogue = sqlite3.connect(":memory:")
    lexstore.create_catalogue_schema(catalogue)
    for path, sentence in [(ALPHA, "™ Services replied."), (BETA, "Services replied.")]:
        raw = f"---\ntype: insight\n---\n\n{sentence}\n".encode()
        page = find_corpus.parse_page(tmp_path / path, 0.0, tmp_path, content=raw, resolved_relative=path)
        state = semantic_index.current_parent_index_state(tmp_path, path, source=raw.decode())
        lexical = lexstore.page_rows(tmp_path, path, raw, page=page, state=state, mtime_ns=0,
                                     in_kb=True, in_vault=True)
        lexstore.write_page_rows(catalogue, lexical)

    first = lexstore.name_mention_candidates(catalogue, "tm services", after=0, limit=1, indexed=True)
    assert [rel for _rowid, rel in first] == [ALPHA]
    assert not lexstore.name_mention_candidates(catalogue, "tm services", after=first[0][0],
                                               limit=1, indexed=True)
    lexstore.delete_page_rows(catalogue, ALPHA)
    assert not lexstore.name_mention_candidates(catalogue, "tm services", after=0, limit=1, indexed=True)


def test_large_alias_edit_yields_even_when_names_match_no_pages(tmp_path: Path) -> None:
    conn = sqlite3.connect(":memory:")
    epistemic_graph.create_row_schema(conn, publication=False)
    lexstore.create_catalogue_schema(conn)
    walks = [name_mention_pass.Walk(f"generated alias {i}", frozenset({HARBOUR})) for i in range(500)]
    lookups = []
    conn.set_trace_callback(lookups.append)

    found, remaining, ended = name_mention_pass.advance(
        conn, walks, names=name_mentions.index_spellings([]), covered=(),
        candidates=name_mention_pass.StoreCandidates(conn, tmp_path),
    )

    assert not found and not ended and len(remaining) == 500
    assert 0 < len(lookups) <= name_mention_pass.NAME_MENTION_BATCH


class _Pages:
    """A catalogue without a name index: the walks must scan it."""

    def __init__(self, texts: dict[str, str]) -> None:
        self.texts, self.scans, self.reads = texts, 0, []

    def seek(self, key: str, after: str, size: int) -> None:
        return None

    def scan(self, after: str, size: int) -> list[tuple[str, str]]:
        self.scans += 1
        held = after.removeprefix(name_mention_pass.SCAN)
        return [(path, f"{name_mention_pass.SCAN}{path}") for path in sorted(self.texts) if path > held][:size]

    def sources(self, paths) -> dict[str, str]:
        self.reads.extend(paths)
        return {path: self.texts[path] for path in paths}


def test_name_walks_without_an_index_share_one_scan() -> None:
    conn = sqlite3.connect(":memory:")
    epistemic_graph.create_row_schema(conn, publication=False)
    index = name_mentions.build_index([
        SimpleNamespace(path="E/Reed.md", names=("Reed Harbour", "Reed")),
        SimpleNamespace(path="E/Willow.md", names=("Willow",)),
    ])
    texts = {f"Notes/{number:02}.md": "The reed bed and the willow tree." for number in range(30)}
    texts.update({"Notes/07.md": "Reed Harbour opened.", "Notes/19.md": "Willow replied."})
    pages = _Pages(texts)
    walks = [name_mention_pass.Walk(key, frozenset({"E/Reed.md"}), phase=name_mention_pass.CANDIDATES)
             for key in ("reed", "reed harbour", "willow")]

    found, remaining, ended = name_mention_pass.advance(
        conn, walks, names=index, covered=(), candidates=pages,
    )

    assert sorted(found) == ["Notes/07.md", "Notes/19.md"]
    assert (pages.scans, sorted(pages.reads)) == (1, sorted(texts))
    assert not remaining and len(ended) == 3


class _Indexed(_Pages):
    """A catalogue with a name index: each walk seeks the pages that may hold its key."""

    def seek(self, key: str, after: str, size: int) -> list[tuple[str, str]]:
        held = [(path, f"index:{path}") for path in sorted(self.texts) if key in self.texts[path].lower()]
        return [(path, position) for path, position in held if position > after][:size]


def test_a_long_name_walk_leaves_a_later_walk_its_share_of_a_step() -> None:
    """A step spent its budget on the walks in key order, so a long walk held back every walk that
    sorts after it until it ended."""
    conn = sqlite3.connect(":memory:")
    epistemic_graph.create_row_schema(conn, publication=False)
    index = name_mentions.build_index([
        SimpleNamespace(path="E/Reed.md", names=("Reed Harbour",)),
        SimpleNamespace(path="E/Willow.md", names=("Willow Lane",)),
    ])
    texts = {f"Notes/reed-{number:02}.md": "Reed Harbour opened." for number in range(60)}
    texts.update({f"Notes/willow-{number:02}.md": "Willow Lane opened." for number in range(60)})
    walks = [
        name_mention_pass.Walk("reed harbour", frozenset({"E/Reed.md"}), phase=name_mention_pass.CANDIDATES),
        name_mention_pass.Walk("willow lane", frozenset({"E/Willow.md"}), phase=name_mention_pass.CANDIDATES),
    ]

    found, remaining, ended = name_mention_pass.advance(
        conn, walks, names=index, covered=(), candidates=_Indexed(texts),
    )

    assert not ended
    positions = {walk.name_key: walk.after for walk in remaining}
    assert positions["reed harbour"] > "index:Notes/reed-00.md"
    assert positions["willow lane"] > "index:Notes/willow-00.md"
    assert len(found) == name_mention_pass.NAME_MENTION_BATCH


def test_unlinked_entity_names_derive_page_and_unit_edges(tmp_path: Path) -> None:
    fields = {"type": "entity", "entity_type": "library", "status": "active"}
    titles = ("Sable Atlas", "Nacre Station", "Oriole Cabinet", "Juniper Ledger", "Ibis Desk", "Rose Vault",
              "Flint Registry", "Harbour Exchange")
    paths = {title: f"Knowledge Base/Entities/Libraries/{title}.md" for title in titles}
    entries = [SimpleNamespace(
        rel_path=paths[title],
        frontmatter={**fields, "title": title, "aliases": ["Acorn"] if title in {"Ibis Desk", "Rose Vault"} else []},
    ) for title in titles]
    registry = entity_recurrence.registry_index(entries, entity_types=entity_types.core_registry())
    rel = paths["Sable Atlas"]
    raw = (
        b"---\ntitle: Sable Atlas\ntype: entity\nentity_type: library\nstatus: active\n"
        b"related: ['[[Flint Registry]]']\nsuperseded_by: ['[[Harbour Exchange]]']\n---\n"
        b"# Sable Atlas\n\nNacre Station logged Sable Atlas. Juniper Ledger stays at [[Juniper Ledger]]. "
        b"Flint Registry and Harbour Exchange already appear in the frontmatter.\n\n"
        b"## Observations\n\n- [config] Oriole Cabinet restored Oriole Cabinet. Acorn checked it.\n\n"
        b"<!-- Rose Vault -->\n"
    )
    state = semantic_index.current_parent_index_state(tmp_path, rel, source=raw.decode())
    page = find_corpus.parse_page(tmp_path / rel, 0.0, tmp_path, content=raw, resolved_relative=rel)
    rows = epistemic_graph.page_graph_rows(
        tmp_path, rel, raw, page=page, state=state,
        resolver=WikilinkResolver.from_entries(tmp_path, ((path, title) for title, path in paths.items())),
        type_basis=epistemic_graph.producer_type_basis(tmp_path),
        target_exists=set(paths.values()).__contains__, landing=epistemic_graph._landing_on_disk(tmp_path),
        entity_names=name_mentions.build_index(registry.entries),
    )

    derived = {e.dst_key: e for e in rows.edges if e.origin == relation_registry.NAME_MENTION_ORIGIN}
    page_edge = derived[f"file:{paths['Nacre Station']}"]
    unit_edge = derived[f"file:{paths['Oriole Cabinet']}"]
    assert len(derived) == 2
    assert page_edge.src_key == f"file:{rel}"
    source_unit = next(node for node in rows.nodes if node.node_key == unit_edge.src_key)
    assert source_unit.line_start == 7 and "Oriole Cabinet" in source_unit.text
    assert unit_edge.metadata["count"] == 2
    assert unit_edge.metadata["line"] == 7
    assert {key for key, _, _ in rows.dependencies if key.startswith("name_mention:")} == {
        "name_mention:nacre station", "name_mention:oriole cabinet",
    }
    assert {key for key, _, _ in rows.dependencies} >= {"flint registry", "harbour exchange"}


def test_file_mode_graph_rebuild_publishes_a_labelled_mention(tmp_path: Path) -> None:
    entity = "Knowledge Base/Entities/Libraries/Flint Registry.md"
    _write(tmp_path, entity, "---\ntitle: Flint Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n")
    text = "---\ntitle: New record\ntype: insight\n---\n# New record\n\nFlint Registry logged the change.\n"
    _write(tmp_path, FRESH, text)
    index = epistemic_graph.EpistemicGraphIndex(tmp_path)
    index.rebuild_all()

    assert [(edge["relation_type"], edge["dst_key"]) for edge in index.edges(source_path=FRESH)
            if edge["origin"] == relation_registry.NAME_MENTION_ORIGIN] == [("mentions", f"file:{entity}")]
    assert (tmp_path / FRESH).read_text() == text


def _mention_targets(index: epistemic_graph.EpistemicGraphIndex, source: str) -> list[str]:
    return [edge["dst_key"] for edge in index.edges(source_path=source)
            if edge["origin"] == relation_registry.NAME_MENTION_ORIGIN]


def _entity(root: Path, title: str) -> str:
    rel = f"Knowledge Base/Entities/Libraries/{title}.md"
    _write(root, rel, f"---\ntitle: {title}\ntype: entity\nentity_type: library\nstatus: active\n---\n")
    return rel


def _companion(root: Path, rel: str, *, media_type: str, extracted: str, caption: str = "", notes: str = "",
               boundary: str = "<!-- exomem:sidecar-preserved-notes -->\n") -> None:
    """A sidecar page as the preserve writer lays it out: caption, extracted text, then the owner's notes."""
    description = f"## Description\n\n{caption}\n\n" if caption else ""
    after = f"\n{boundary}## Preserved notes\n\n{notes}\n" if notes else ""
    _write(root, rel, (
        f"---\ntype: source\ntitle: Capture\nmedia_type: {media_type}\nextracted_by: ocr-engine\n---\n"
        f"# Capture\n\n{description}## Extracted text\n\n{extracted}\n{after}"
    ))


def test_an_image_companion_derives_no_mention_from_its_extracted_text_alone(tmp_path: Path) -> None:
    flint, harbour, nacre = (_entity(tmp_path, title) for title in ("Flint Registry", "Harbour Exchange", "Nacre Station"))
    companion = "Knowledge Base/Sources/Images/window-capture.md"
    _companion(
        tmp_path, companion, media_type="image", extracted="Flint Registry logged the change.",
        caption="Harbour Exchange sketched on a whiteboard.", notes="Nacre Station owns the follow-up.",
    )
    _write(tmp_path, FRESH, "---\ntitle: New record\ntype: insight\n---\n# New record\n\nFlint Registry logged the change.\n")
    index = epistemic_graph.EpistemicGraphIndex(tmp_path)
    index.rebuild_all()

    assert _mention_targets(index, FRESH) == [f"file:{flint}"]
    assert sorted(_mention_targets(index, companion)) == sorted([f"file:{harbour}", f"file:{nacre}"])
    # A name walk finds a page to re-derive by the same reading, so it offers no key for the extraction.
    names = name_mentions.index_frontmatter(tmp_path, [(rel, {
        "type": "entity", "entity_type": "library", "status": "active", "title": Path(rel).stem})
        for rel in (flint, harbour, nacre)])
    assert name_mentions.keys_in_prose(companion, (tmp_path / companion).read_text(), names) == {
        "harbour exchange", "nacre station"}


def test_a_legacy_companion_without_an_ownership_boundary_derives_nothing(tmp_path: Path) -> None:
    """Behind non-empty extracted text, a `## Preserved notes` title alone proves no owner for what follows."""
    _entity(tmp_path, "Nacre Station")
    companion = "Knowledge Base/Sources/Images/legacy-capture.md"
    _companion(tmp_path, companion, media_type="image", extracted="Dock plan v2.", notes="Nacre Station owns the follow-up.",
               boundary="")
    index = epistemic_graph.EpistemicGraphIndex(tmp_path)
    index.rebuild_all()

    assert _mention_targets(index, companion) == []


def test_a_document_extraction_still_derives_a_mention(tmp_path: Path) -> None:
    """A document's text is read without a model, so only the model engines' kinds are masked."""
    flint = _entity(tmp_path, "Flint Registry")
    report = "Knowledge Base/Sources/Documents/report.md"
    _companion(tmp_path, report, media_type="pdf", extracted="Flint Registry logged the change.")
    index = epistemic_graph.EpistemicGraphIndex(tmp_path)
    index.rebuild_all()

    assert _mention_targets(index, report) == [f"file:{flint}"]


def test_a_table_header_cell_derives_no_mention_while_a_prose_sentence_does(tmp_path: Path) -> None:
    surface = _entity(tmp_path, "Surface")
    table = "| Surface | Result |\n| --- | --- |\n| left | passed |\n"
    _write(tmp_path, FRESH, f"---\ntitle: New record\ntype: insight\n---\n# New record\n\n{table}\nSurface check passed.\n")
    headed = "Knowledge Base/Notes/headed.md"
    _write(tmp_path, headed, f"---\ntitle: Headed\ntype: insight\n---\n# Headed\n\n{table}")
    index = epistemic_graph.EpistemicGraphIndex(tmp_path)
    index.rebuild_all()

    [edge] = [e for e in index.edges(source_path=FRESH) if e["origin"] == relation_registry.NAME_MENTION_ORIGIN]
    assert edge["dst_key"] == f"file:{surface}"
    # The one match is the sentence on body line 7, not the header cell on line 3.
    assert (edge["metadata"]["count"], edge["metadata"]["line"]) == (1, 7)
    assert _mention_targets(index, headed) == []


def test_inbound_and_orphan_audit_keep_mentions_separate_from_links(tmp_path: Path) -> None:
    linked = "Knowledge Base/Entities/Libraries/Flint Registry.md"
    orphan = "Knowledge Base/Entities/Libraries/Porcelain Cabinet.md"
    for path, title in [(linked, "Flint Registry"), (orphan, "Porcelain Cabinet")]:
        _write(tmp_path, path, f"---\ntitle: {title}\ntype: entity\nentity_type: library\nstatus: active\n---\n")
    _write(tmp_path, ALPHA, "---\ntype: insight\n---\n\nFlint Registry and Porcelain Cabinet met.\n")
    _write(tmp_path, BETA, "---\ntype: insight\n---\n\nFlint Registry recorded the meeting.\n")
    _write(tmp_path, GAMMA, "---\ntype: insight\n---\n\n[[Flint Registry]] and `[[Porcelain Cabinet]]`.\n")
    epistemic_graph.EpistemicGraphIndex(tmp_path).rebuild_all()

    first = commands.op_list_inbound_links(tmp_path, target=linked, limit=1)
    assert [(row["path"], row["origin"]) for row in first["inbound"]] == [(GAMMA, "wikilink")]
    assert first["count"] == 1
    mentions = first["derived_mentions"]
    assert [(row["path"], row["origin"]) for row in mentions["mentions"]] == [(ALPHA, "name_mention")]
    second = commands.op_connect_memory(
        tmp_path, operation="inbound-links", target="Entities/Libraries/Flint Registry",
        continuation=mentions["continuation"], limit=1,
    )
    assert [row["path"] for row in second["derived_mentions"]["mentions"]] == [BETA]
    assert "continuation" not in second["derived_mentions"]

    report = commands.op_audit(tmp_path, categories=["orphan_entity"])
    assert {finding["path"] for finding in report["findings"]} == {orphan}
    assert report["metadata"]["entities_with_only_name_mentions"] == {"status": "available", "count": 1}


@pytest.mark.parametrize("related, linked", [
    ("[[Flint Registry]]", "[[Flint Registry.md]]"),
    ("[[Knowledge Base/Notes/target]]", "[[Knowledge Base/Notes/target.md]]"),
])
def test_a_body_link_that_repeats_a_frontmatter_target_keeps_the_page_derivable(
    tmp_path: Path, related: str, linked: str,
) -> None:
    for title in ("Flint Registry", "Nacre Station"):
        _write(tmp_path, f"Knowledge Base/Entities/Libraries/{title}.md",
               f"---\ntitle: {title}\ntype: entity\nentity_type: library\nstatus: active\n---\n")
    _write(tmp_path, "Knowledge Base/Notes/target.md", "---\ntype: insight\n---\n\nA target note.\n")
    _write(tmp_path, FRESH, f"---\ntype: insight\nrelated: ['{related}']\n---\n\nSee {linked}. Nacre Station opened.\n")
    index = epistemic_graph.EpistemicGraphIndex(tmp_path)

    index.rebuild_all()

    assert [edge["dst_key"] for edge in index.edges(source_path=FRESH)
            if edge["origin"] == relation_registry.NAME_MENTION_ORIGIN] == [
        "file:Knowledge Base/Entities/Libraries/Nacre Station.md",
    ]
