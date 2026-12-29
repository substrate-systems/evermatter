"""A persisted `entity_recurrence` sweep answers exactly as a full sweep.

The store is read through, so the only claims worth testing are the two a user
depends on: the findings never differ from a full sweep of current files, for the
owner and for a restricted audience, and an unchanged page is not read again.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from evermatter import (
    access,
    audit,
    call_spans,
    entity_evidence,
    entity_recurrence,
    find,
    find_corpus,
    markdown_relations,
    request_budget,
)
from evermatter import vault as vault_module
from evermatter.governance import egress, membership, policy, raw_protection
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

KB = "Knowledge Base"
NOTES = f"{KB}/Notes"
HIDDEN = f"{NOTES}/Withheld"
RESTRICTED = RequestPrincipal(audience_id="external", surface="mcp", resolved=True)
SCOPE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
RULE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FB0"
LATENCY_CORPUS_SIZE = 2_000
# The work counts cannot catch a slower walk or aggregation; allow ample runner headroom.
WARM_CPU_SECONDS_CEILING = 6.0
#: Far past the store's racy window, so a fixture file never looks freshly written.
LONG_AGO_NS = 1_600_000_000_000_000_000


def _page(title: str, body: str, *, sources: tuple[str, ...] = (), kind: str = "insight") -> str:
    source_lines = "".join(f'  - "[[{source}]]"\n' for source in sources)
    return (
        f"---\ntype: {kind}\ntitle: {title}\nstatus: active\n"
        + (f"sources:\n{source_lines}" if sources else "")
        + f"---\n# {title}\n\n{body}\n"
    )


def _entity(title: str, aliases: tuple[str, ...] = ()) -> str:
    return (
        f"---\ntype: entity\ntitle: {title}\nentity_type: organization\nstatus: active\n"
        f"aliases: {json.dumps(list(aliases))}\n---\n# {title}\n"
    )


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(LONG_AGO_NS, LONG_AGO_NS))
    return path


def _fixture_files() -> dict[str, str]:
    relation_kind = sorted(markdown_relations.RELATION_TYPES)[0]
    return {
        # An Entity with an alias: the registry the frames and hydration resolve against.
        f"{KB}/Entities/Organizations/amber-guild.md": _entity("Amber Guild", ("Amber Co",)),
        # One identity three origins reach for, typed three ways, plus anchor frames.
        f"{NOTES}/cobalt-1.md": _page(
            "Cobalt 1",
            "Cobalt Works is an organization.\n\nWe use Cobalt Works. Cobalt Works builds Amber Guild.",
            sources=("Source A",),
        ),
        f"{NOTES}/cobalt-2.md": _page(
            "Cobalt 2", "organization: Cobalt Works.", sources=("Source B",)
        ),
        f"{NOTES}/cobalt-3.md": _page(
            "Cobalt 3", "Membership: Cobalt Works.", sources=("Source C",)
        ),
        # Resolved by the registry: one context links the Entity, one relates to it, one does not.
        f"{NOTES}/amber-1.md": _page(
            "Amber 1", "Membership: [[Amber Guild|Amber Guild]].", sources=("Source D",)
        ),
        f"{NOTES}/amber-2.md": _page(
            "Amber 2",
            f"Amber Guild is an organization.\n\n## Relations\n\n- {relation_kind} [[Amber Guild]]",
            sources=("Source E",),
        ),
        f"{NOTES}/amber-3.md": _page(
            "Amber 3", "organization: Amber Guild.", sources=("Source F",)
        ),
        # Qualifies for the restricted audience only: the hidden page joins two Sources.
        f"{NOTES}/violet-1.md": _page(
            "Violet 1", "Violet Circle is an organization.", sources=("Source V1",)
        ),
        f"{NOTES}/violet-2.md": _page(
            "Violet 2", "organization: Violet Circle.", sources=("Source V2",)
        ),
        f"{NOTES}/violet-3.md": _page(
            "Violet 3", "Membership: Violet Circle.", sources=("Source V3",)
        ),
        f"{HIDDEN}/violet-hidden.md": _page(
            "Violet Hidden",
            "Violet Circle is an organization.",
            sources=("Source V1", "Source V2"),
        ),
        # The wikilink lane: two pages link a name nothing defines.
        f"{NOTES}/quill-1.md": _page("Quill 1", "See [[Quill Press]]."),
        f"{NOTES}/quill-2.md": _page("Quill 2", "Also [[Quill Press]]."),
        f"{NOTES}/index.md": _page("Index", "- [[Quill Press]]\n- [[Marlow Hall]]"),
        f"{NOTES}/fenced.md": _page(
            "Fenced", "```\nCobalt Works is an organization.\n[[Marlow Hall]]\n```"
        ),
        f"{NOTES}/carrier.md": _page(
            "Carrier",
            "<!-- exomem-origin: [[Marlow Hall]] Cobalt Works is an organization. -->\nPlain text.",
        ),
        # Excluded from every read surface by `_access.yaml`: read live, never stored.
        f"{KB}/Private/secret.md": _page("Secret", "Cobalt Works is an organization."),
        # Raw-protected by its name: read live, never stored, and still the fourth Cobalt origin.
        f"{NOTES}/{raw_protection.PREFIX}cobalt-raw.md": _page(
            "Cobalt Raw", "Cobalt Works is an organization.", sources=("Source R",)
        ),
        # Frames only once `collective` becomes a cue noun.
        f"{NOTES}/teal-1.md": _page(
            "Teal 1", "Teal Union is a collective.", sources=("Source T1",)
        ),
        f"{NOTES}/teal-2.md": _page("Teal 2", "collective: Teal Union.", sources=("Source T2",)),
        f"{NOTES}/teal-3.md": _page("Teal 3", "Membership: Teal Union.", sources=("Source T3",)),
    }


def _build(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    for rel, text in _fixture_files().items():
        _write(vault, rel, text)
    _write(vault, f"{KB}/_access.yaml", "excluded:\n  - Private\n")
    _write(
        vault,
        f"{KB}/_Governance/scopes/withheld.yaml",
        f'governance_version: 1\nid: {SCOPE_ID}\nname: Withheld\npaths: ["Notes/Withheld/**"]\n',
    )
    _write(
        vault,
        f"{KB}/_Governance/rules/withheld.yaml",
        f'governance_version: 1\nid: {RULE_ID}\nscope_ids: ["{SCOPE_ID}"]\n'
        f"audience: external\nceiling: {egress.LEVEL_NONE}\n",
    )
    return vault


def _reset_caches() -> None:
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    find.clear_cache()


def _scope(principal: RequestPrincipal | None):
    return library_scope() if principal is None else request_scope(principal)


def _findings_text(findings: list[audit.AuditFinding]) -> str:
    return json.dumps(
        [dataclasses.asdict(finding) for finding in findings], sort_keys=True, default=str
    )


def _full_sweep(vault: Path, principal: RequestPrincipal | None) -> str:
    """The oracle: the findings of the sweep that parses every page and reads no store."""
    _reset_caches()
    with _scope(principal):
        pages = audit._parse_all(vault_module.kb_root(vault), vault)
        return _findings_text(audit._check_entity_recurrence(vault, pages))


def _stored_sweep(vault: Path, principal: RequestPrincipal | None) -> tuple[str, dict]:
    """The findings of one explicit entity_recurrence audit, which reads the store, and its refresh counters."""
    _reset_caches()
    token = f"entity-evidence-test-{time.monotonic_ns()}"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    try:
        with _scope(principal):
            report = audit.audit(vault, categories=["entity_recurrence"])
    finally:
        spans = call_spans.pop_call_spans(token)
        call_spans.MCP_CALL_TOKEN.reset(handle)
    refresh = next((span for span in spans if span["name"] == "entity_evidence.refresh"), {})
    counters = {
        key: value
        for key, value in refresh.get("fields", {}).items()
        if key not in call_spans.CPU_FIELDS
    }
    return _findings_text(report.findings), counters


OWNER_FIRST = (None, RESTRICTED)
RESTRICTED_FIRST = (RESTRICTED, None)


def _both_audiences_match_a_full_sweep(
    vault: Path, order: tuple[RequestPrincipal | None, ...] = OWNER_FIRST
) -> dict:
    """Assert store == full for the owner and a restricted audience, sweeping in `order`;
    return the owner's counters."""
    counters: dict = {}
    for principal in order:
        full = _full_sweep(vault, principal)
        stored, fields = _stored_sweep(vault, principal)
        assert stored == full, f"store path diverged for {principal or 'the owner'}"
        if principal is None:
            counters = fields
    return counters


def _utime_preserving_rewrite(path: Path, text: str) -> None:
    """An out-of-band edit that keeps the size and restores the modification time."""
    before = path.stat()
    assert len(text.encode()) == before.st_size
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def _rewrite_cobalt_3(vault: Path) -> None:
    _write(
        vault,
        f"{NOTES}/cobalt-3.md",
        _page("Cobalt 3", "Membership: Cobalt Works, Quill Press.", sources=("Source C",)),
    )


def _delete_quill_2(vault: Path) -> None:
    (vault / f"{NOTES}/quill-2.md").unlink()


def _rename_violet_2(vault: Path) -> None:
    (vault / f"{NOTES}/violet-2.md").rename(vault / f"{NOTES}/violet-2b.md")


def _create_cobalt_entity(vault: Path) -> None:
    _write(vault, f"{KB}/Entities/Organizations/cobalt-works.md", _entity("Cobalt Works"))


def _change_amber_alias(vault: Path) -> None:
    _write(
        vault,
        f"{KB}/Entities/Organizations/amber-guild.md",
        _entity("Amber Guild", ("Amber Syndicate",)),
    )


def _share_a_source(vault: Path) -> None:
    _write(
        vault,
        f"{NOTES}/violet-3.md",
        _page("Violet 3", "Membership: Violet Circle.", sources=("Source V1",)),
    )


def _create_entity_titled_we(vault: Path) -> None:
    _write(vault, f"{KB}/Entities/Organizations/we.md", _entity("We"))


def _same_size_out_of_band_rewrite(vault: Path) -> None:
    path = vault / f"{NOTES}/cobalt-2.md"
    _utime_preserving_rewrite(path, path.read_text(encoding="utf-8").replace("Cobalt", "Cobolt"))


def _add_a_cue_noun(vault: Path) -> None:
    _write(
        vault,
        f"{KB}/_Schema/entity-types.yaml",
        "schema_version: 1\nentity_types:\n  community:\n    folder: Communities\n"
        "    label: Community\n    aliases: []\n    cue_nouns: [collective]\n"
        "    capture_guidance: A stable synthetic community identity.\n"
        "    parent: organization\n    status: active\n",
    )


def _link_three_notes(vault: Path, verb: str) -> None:
    for index in (1, 2, 3):
        _write(
            vault,
            f"{NOTES}/harbour-{index}.md",
            _page(f"Harbour {index}", f"{verb} [[Harbour/Quill Works]]."),
        )


def _link_into_an_empty_folder(vault: Path) -> None:
    (vault / KB / "Harbour").mkdir()
    _link_three_notes(vault, "See")


def _create_the_folders_first_page(vault: Path) -> None:
    _write(vault, f"{KB}/Harbour/plan.md", _page("Plan", "The harbour plan."))


def _withhold_the_folder_and_edit_the_links(vault: Path) -> None:
    scope_id, rule_id = "01ARZ3NDEKTSV4RRFFQ69G5FB1", "01ARZ3NDEKTSV4RRFFQ69G5FB2"
    _write(
        vault,
        f"{KB}/_Governance/scopes/harbour.yaml",
        f'governance_version: 1\nid: {scope_id}\nname: Harbour\npaths: ["Harbour/**"]\n',
    )
    _write(
        vault,
        f"{KB}/_Governance/rules/harbour.yaml",
        f'governance_version: 1\nid: {rule_id}\nscope_ids: ["{scope_id}"]\n'
        f"audience: external\nceiling: {egress.LEVEL_NONE}\n",
    )
    _link_three_notes(vault, "Also")


def _edit_the_links_again(vault: Path) -> None:
    _link_three_notes(vault, "Again")


def _stored_pages(vault: Path, *, kind: str) -> set[str]:
    """Walk the fixture independently of the store: non-Entities or Entities pages."""
    pages = {
        path.relative_to(vault).as_posix()
        for path in (vault / KB).rglob("*.md")
        if not path.relative_to(vault).as_posix().startswith(f"{KB}/Private/")
        and not path.relative_to(vault).as_posix().startswith(f"{HIDDEN}/")
        and not raw_protection.marked(path.relative_to(vault).as_posix())
    }
    entities = {rel for rel in pages if rel.startswith(f"{KB}/Entities/")}
    return entities if kind == "entities" else pages - entities


@pytest.mark.parametrize("trust_ctime", [True, False], ids=["stat-identity", "hash-every-row"])
def test_store_path_matches_a_full_sweep_for_every_audience_across_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trust_ctime: bool
) -> None:
    monkeypatch.setattr(vault_module, "STAT_GENERATION_TRUSTED", trust_ctime)
    # A change time cannot be backdated, so close the racy window: which identity path a row
    # takes then never depends on how long the sweeps took.
    monkeypatch.setattr(entity_evidence, "RACY_WINDOW_NS", 0)
    vault = _build(tmp_path)

    # Cold build: every page this audience may see, bar the two never-stored ones, is extracted.
    owner_full = _full_sweep(vault, None)
    restricted_full = _full_sweep(vault, RESTRICTED)
    assert "violet circle" in restricted_full and "violet circle" not in owner_full, (
        "the hidden page must change what the restricted audience sees"
    )
    assert "quill press" in owner_full and "cobalt works" in owner_full
    counters = _both_audiences_match_a_full_sweep(vault)
    expected_cold = len(_stored_pages(vault, kind="rest")) + len(
        _stored_pages(vault, kind="entities")
    )
    assert counters["pages_reextracted"] == expected_cold + 1  # the hidden page is the owner's own
    assert counters["pages_volatile"] == 2  # the excluded and the raw-protected page are read live
    with contextlib.closing(sqlite3.connect(entity_evidence.store_path(vault))) as conn:
        stored_paths = {path for (path,) in conn.execute("SELECT path FROM pages")}
    assert f"{KB}/Private/secret.md" not in stored_paths, "an excluded page stored content"
    assert not any(raw_protection.marked(path) for path in stored_paths), (
        "a raw-protected page stored content"
    )
    assert f"{NOTES}/cobalt-1.md" in stored_paths

    steps: list[tuple[str, Callable[[Path], None], int | Callable[[Path], int]]] = [
        ("edit a page", _rewrite_cobalt_3, 1),
        ("delete a page", _delete_quill_2, 0),
        ("rename a page", _rename_violet_2, 1),
        ("create an Entity", _create_cobalt_entity, 1),
        ("change an alias", _change_amber_alias, 1),
        ("change a shared Source", _share_a_source, 1),
        ("create an Entity titled We", _create_entity_titled_we, 1),
        ("rewrite a page out of band, keeping size and mtime", _same_size_out_of_band_rewrite, 1),
        (
            "add a cue noun to the entity-type registry",
            _add_a_cue_noun,
            lambda root: len(_stored_pages(root, kind="rest")) + 1,  # plus the owner's hidden page
        ),
    ]
    for name, mutate, expected in steps:
        mutate(vault)
        counters = _both_audiences_match_a_full_sweep(vault)
        want = expected(vault) if callable(expected) else expected
        assert counters["pages_reextracted"] == want, f"{name}: re-extracted {counters}"
        # A second sweep of the unchanged vault reads no page again.
        _, again = _stored_sweep(vault, None)
        assert again["pages_reextracted"] == 0, f"{name}: a repeat sweep re-extracted {again}"

    # `[[Harbour/Quill Works]]` names `Quill Works` under a folder `Harbour/` that holds a page the
    # audience sees, and the whole title otherwise. Each audience must get its own reading whichever
    # audience's sweep read the page first, and a folder that gains a page changes the reading.
    slashed = [
        (
            "link a slashed name while its folder holds no page",
            _link_into_an_empty_folder,
            OWNER_FIRST,
            "Harbour/Quill Works",
            "Harbour/Quill Works",
            3,
        ),
        (
            "create the first page in that folder",
            _create_the_folders_first_page,
            OWNER_FIRST,
            "Quill Works",
            "Quill Works",
            1,
        ),
        (
            "withhold that page from the external audience",
            _withhold_the_folder_and_edit_the_links,
            OWNER_FIRST,
            "Quill Works",
            "Harbour/Quill Works",
            3,
        ),
        (
            "edit the links, the external audience sweeping first",
            _edit_the_links_again,
            RESTRICTED_FIRST,
            "Quill Works",
            "Harbour/Quill Works",
            0,
        ),
    ]
    for name, mutate, order, owner_reads, restricted_reads, expected in slashed:
        mutate(vault)
        assert f'"candidate": "{owner_reads}"' in _full_sweep(vault, None), name
        assert f'"candidate": "{restricted_reads}"' in _full_sweep(vault, RESTRICTED), name
        counters = _both_audiences_match_a_full_sweep(vault, order)
        assert counters["pages_reextracted"] == expected, f"{name}: re-extracted {counters}"
        _, again = _stored_sweep(vault, None)
        assert again["pages_reextracted"] == 0, f"{name}: a repeat sweep re-extracted {again}"


def test_a_warm_sweep_of_a_large_vault_extracts_no_page_and_stays_cheap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A change time cannot be backdated, so close the racy window: the cold sweep's rows then stand
    # on their stat identity, as the rows of pages that nobody edited in the last seconds do.
    monkeypatch.setattr(vault_module, "STAT_GENERATION_TRUSTED", True)
    monkeypatch.setattr(entity_evidence, "RACY_WINDOW_NS", 0)
    vault = tmp_path / "vault"
    _write(
        vault, f"{KB}/Entities/Organizations/amber-guild.md", _entity("Amber Guild", ("Amber Co",))
    )
    for index in range(LATENCY_CORPUS_SIZE):
        body = (
            "Amber guild is an organization that maintains the shared tools."
            if index % 2 == 0
            else "Membership: amber guild. We use the survey notes on Tuesday."
        )
        _write(
            vault,
            f"{NOTES}/note-{index:04d}.md",
            _page(f"Note {index}", body, sources=(f"Source {index}",)),
        )

    _, cold = _stored_sweep(vault, None)
    reads = 0
    read_page_bytes = find_corpus.read_page_bytes

    def counted_read(*args, **kwargs):
        nonlocal reads
        reads += 1
        return read_page_bytes(*args, **kwargs)

    monkeypatch.setattr(find_corpus, "read_page_bytes", counted_read)
    started = time.thread_time()
    _, fields = _stored_sweep(vault, None)
    warm_cpu = time.thread_time() - started

    assert cold["pages_reextracted"] == LATENCY_CORPUS_SIZE + 1
    # The warm sweep answers from the stored rows: it extracts no page and reads no page's bytes,
    # also not to compare a page whose stat identity changed.
    assert fields["pages_reextracted"] == 0, fields
    assert reads == 0, f"the warm sweep read {reads} pages"
    assert warm_cpu < WARM_CPU_SECONDS_CEILING, (
        f"warm sweep {warm_cpu:.3f}s exceeds the {WARM_CPU_SECONDS_CEILING:.1f}s CPU ceiling"
    )


def test_a_sweep_its_deadline_stops_keeps_the_pages_it_extracted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request that the deadline stops mid-sweep must not throw away the pages it read.

    After a release reset the store, each review request re-read the whole vault and lost it all.
    """
    # Each read can be cached, regardless of the order the filesystem returns the pages.
    vault = tmp_path / "vault"
    bodies = (
        "Cobalt Works is an organization.",
        "organization: Cobalt Works.",
        "Membership: Cobalt Works.",
    )
    for index, body in enumerate(bodies):
        _write(
            vault,
            f"{NOTES}/note-{index}.md",
            _page(f"Note {index}", body, sources=(f"Source {index}",)),
        )
    _, cold = _stored_sweep(vault, None)
    entity_evidence.reset(vault)
    budget = request_budget.RequestBudget(seconds=50)
    cached_paths: list[str] = []
    page_evidence = entity_recurrence.page_evidence

    def stop_after_two(page, **kwargs):
        evidence = page_evidence(page, **kwargs)
        # An excluded or raw-protected page is read live and cannot be reused by the next sweep.
        if access.is_indexable(vault, page.rel_path) and not raw_protection.marked(page.rel_path):
            cached_paths.append(page.rel_path)
            if len(cached_paths) == 2:
                request_budget.current().deadline = 0.0
        return evidence

    monkeypatch.setattr(entity_recurrence, "page_evidence", stop_after_two)
    _reset_caches()
    stopped = audit.audit(vault, categories=["entity_recurrence"], budget=budget)
    monkeypatch.undo()

    assert "audit.entity_recurrence" in budget.truncated
    assert stopped.findings == []
    findings, warm = _stored_sweep(vault, None)
    assert warm["pages_reextracted"] == cold["pages_reextracted"] - 2
    expected = _full_sweep(vault, None)
    assert json.loads(expected)
    assert findings == expected


def test_a_stored_row_that_does_not_decode_never_changes_an_answer(tmp_path: Path) -> None:
    vault = _build(tmp_path)
    full = _full_sweep(vault, None)
    _stored_sweep(vault, None)
    with contextlib.closing(sqlite3.connect(entity_evidence.store_path(vault))) as conn:
        conn.execute(
            "UPDATE pages SET head = '{not json' WHERE path = ?", (f"{NOTES}/cobalt-1.md",)
        )
        conn.commit()

    # The first sweep falls back to the full sweep and drops the store; the second rebuilds it.
    for attempt in ("falls back", "rebuilds"):
        stored, _ = _stored_sweep(vault, None)
        assert stored == full, f"the sweep that {attempt} answered differently"


def test_a_file_number_above_the_sqlite_range_is_stored_and_matched_again(tmp_path, monkeypatch):
    """Windows reports unsigned file numbers that an SQLite INTEGER cannot hold as they are."""
    vault = _build(tmp_path)
    identity = entity_evidence._identity

    class LargeFileNumber:
        def __init__(self, info: os.stat_result) -> None:
            self._info = info
            self.st_ino = (1 << 64) - info.st_ino

        def __getattr__(self, name: str):
            return getattr(self._info, name)

    monkeypatch.setattr(entity_evidence, "_identity", lambda info: identity(LargeFileNumber(info)))

    _, cold = _stored_sweep(vault, None)
    _, warm = _stored_sweep(vault, None)

    assert cold["pages_reextracted"] > 0
    assert warm["pages_reextracted"] == 0


def test_a_stored_copy_with_a_long_number_is_read_back():
    fields = {"measure": 16 ** 1000}  # shorter in the hexadecimal digits of a page than in a stored copy
    page = entity_evidence.PageEvidence(path="Notes/Tide.md", title="Tide", status=None, registry_facts=None, frontmatter=fields)
    head, _facts = entity_evidence._encode(page)
    assert entity_evidence._decode_head("Notes/Tide.md", head).frontmatter == fields
