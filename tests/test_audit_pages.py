"""An audit reads its pages one at a time, and finds what it found with every page in hand."""

from __future__ import annotations

import copy
import datetime as dt
import weakref
from pathlib import Path

import pytest

from evermatter import artifact_role_state, attention, audit_pages, find_types, semantic_contract
from evermatter import audit as audit_module
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope

TODAY = dt.date(2026, 9, 1)
EVERY_CHECK = sorted({*audit_module.ALL_CATEGORIES, *audit_module.OPTIONAL_CATEGORIES})


def _write(vault: Path, rel: str, frontmatter: str, body: str) -> None:
    path = vault / "Knowledge Base" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{frontmatter}---\n\n{body}", encoding="utf-8")


def _varied(vault: Path) -> None:
    """Pages that give a finding to each check that compares pages, and to several that read one."""
    for index in range(4):
        _write(
            vault, f"Entities/Vessels/Hull {index}.md",
            f"type: entity\ntitle: Hull {index}\nentity_type: vessel\nstatus: active\nupdated: 2026-01-01\n", "# Hull\n",
        )
        _write(
            vault, f"Entities/Harbors/Quay {index}.md",
            f"type: entity\ntitle: Quay {index}\nentity_type: concept\nstatus: active\nupdated: 2026-01-01\n", "# Quay\n",
        )
    for index in range(12):
        _write(
            vault, f"Notes/Insights/drift-{index:02d}.md",
            f"type: insight\ntitle: Drift {index}\nstatus: active\nproject: atlas\n"
            f"tags: [{'Tide-Gauge' if index % 2 else 'tide_gauge'}]\ncreated: 2025-01-01\nupdated: 2025-01-01\n"
            f"sources: ['[[Notes/Insights/drift-{(index + 1) % 3:02d}]]', '[[Notes/Insights/absent-{index}]]']\n",
            f"See [[Orla Vane]] and [[Notes/Insights/missing-{index}]].\n\n## Prediction\n\n- id: p1\n"
            "- check_by: 2026-01-01\n\nThe tide turns.\n",
        )
    for name, extra in (("old", ""), ("new-a", "supersedes: '[[Notes/Insights/old]]'\n"),
                        ("new-b", "supersedes: '[[Notes/Insights/old]]'\n"),
                        ("rotten", "superseded_by: '[[Notes/Insights/gone]]'\n")):
        _write(vault, f"Notes/Insights/{name}.md",
               f"type: insight\ntitle: {name}\nstatus: active\nupdated: 2026-01-01\n{extra}", "Text.\n")
    _write(vault, "Sources/Articles/unread.md",
           "type: source\nsource_type: article\ntitle: Unread\ncaptured: 2025-01-01\ningested_into: []\n", "Text.\n")


def _run(vault: Path) -> list:
    with library_scope():
        report = audit_module.audit(vault, categories=EVERY_CHECK, today=TODAY)
    return [report.findings, report.summary, report.metadata, report.role_state]


@pytest.mark.parametrize("resident", [False, True], ids=["cold", "resident-corpus"])
def test_an_audit_of_held_pages_finds_what_an_audit_of_page_objects_finds(
    vault: Path, monkeypatch: pytest.MonkeyPatch, resident: bool
) -> None:
    _varied(vault)
    if resident:
        monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
        semantic_contract.reset_corpus_context_cache()
        with library_scope():
            semantic_contract.build_corpus_context(vault)
        assert semantic_contract.resident_pages(vault)
    _run(vault)  # The first audit writes a sidecar that the later ones report on.
    held = _run(vault)
    parse = audit_module._parse_all
    monkeypatch.setattr(audit_module, "_parse_all", lambda *args, **kwargs: list(parse(*args, **kwargs)))
    assert held == _run(vault)
    assert {
        "entity_type_unregistered", "supersession_integrity", "derivation_double_counting", "tag_inconsistency",
        "unprocessed_source", "forward_reference", "prediction_window", "entity_recurrence",
    } <= held[1].keys()
    semantic_contract.reset_corpus_context_cache()


def test_the_review_pass_never_has_every_page_in_hand(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _varied(vault)
    live: list[weakref.ref] = []
    counts: list[int] = []
    build = find_types.ParsedPage.__init__

    def counted(self, *args, **kwargs):
        build(self, *args, **kwargs)
        live[:] = [ref for ref in live if ref() is not None]
        live.append(weakref.ref(self))
        counts.append(len(live))

    with library_scope():
        pages = len(audit_module._parse_all(vault_module.kb_root(vault), vault))
        audit_module.find_module.clear_cache()  # The search cache keeps pages of its own.
        monkeypatch.setattr(find_types.ParsedPage, "__init__", counted)
        audit_module.audit(vault, categories=sorted(attention._TRIAGEABLE_CATEGORIES), today=TODAY)
    assert len(counts) > pages > 20
    assert max(counts) < pages / 2


def test_a_held_page_shares_resident_text_and_comes_back_equal(vault: Path) -> None:
    root = vault
    page = find_types.ParsedPage(
        path=root / "a" / "b.md", rel_path="a/b.md", frontmatter={"tags": ["x"]}, body="Body.\n", title="B",
        mtime=1.5, snapshot_hash="h", frontmatter_valid=False, vault_root=root,
    )
    resident = "\nBody.\n"
    pages = audit_pages.HeldPages()
    pages.append(page, resident)
    pages.append(find_types.ParsedPage(Path("odd.md"), "a/a.md", {}, "Own.\n", "A", 0.0), "Other text\n")
    assert pages._rows[0][1] is resident
    first, second = pages
    assert first == page and first is not page and first.frontmatter is page.frontmatter
    assert second.path == Path("odd.md") and second.body == "Own.\n"
    assert [each.rel_path for each in audit_pages.in_path_order(pages)] == ["a/a.md", "a/b.md"]
    assert audit_pages.by_path(pages)["a/b.md"] == page
    assert list(audit_pages.by_path(pages, ["a/a.md"])) == ["a/a.md"]
    assert audit_pages.by_path(pages, ["a/a.md"]).get("a/b.md") is None
    assert page in pages and len(pages) == 2


def test_the_role_index_holds_no_unit_descriptors_of_a_page_that_it_has_read(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page's descriptors stay in the index to the end of the pass, so it keeps them packed."""
    _varied(vault)
    described = artifact_role_state.describe
    alive: list[weakref.ref] = []
    rows: dict[str, dict] = {}

    class Units(list):
        """A list that a weak reference can name."""

    def watched(*args, **kwargs):
        page = described(*args, **kwargs)
        rows[page["path"]] = copy.deepcopy(page)
        page["units"] = Units(page["units"])
        alive.append(weakref.ref(page["units"]))
        return page

    monkeypatch.setattr(artifact_role_state, "describe", watched)
    with library_scope():
        index = audit_module.audit(vault, categories=["artifact_role_promotion"], today=TODAY).role_state
    assert len(alive) > 10
    assert not [ref for ref in alive if ref() is not None]
    assert any(row["units"] for row in rows.values())
    assert dict(index["pages"]) == rows
    assert list(index["pages"]) == list(rows)
