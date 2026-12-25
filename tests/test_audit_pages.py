"""An audit reads its pages one at a time, and finds what it found with every page in hand."""

from __future__ import annotations

import copy
import datetime as dt
import sys
import uuid
import weakref
from pathlib import Path

import pytest

from evermatter import (
    artifact_role_state,
    attention,
    audit_pages,
    find_types,
    lexstore,
    request_budget,
    semantic_contract,
)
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
    # The audit reports whether the catalogue can answer, and a catalogue that is still being built cannot.
    assert lexstore.ensure_fresh(vault) and lexstore.duplicate_groups(vault) is not None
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
    # Text that nothing else holds, so that its owners can be counted.
    resident = "".join(["\n", "Body.\n"])
    pages = audit_pages.HeldPages()
    owners = sys.getrefcount(resident)
    pages.append(page, resident)
    assert sys.getrefcount(resident) == owners + 1  # The page holds this text and no copy of its body.
    pages.append(find_types.ParsedPage(Path("odd.md"), "a/a.md", {}, "Own.\n", "A", 0.0), "Other text\n")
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


def test_an_audit_under_a_request_budget_is_complete_over_pages_that_many_links_name(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The role pass reads a hub once for many links. Rows read, not time, end the budget here."""
    notes = vault / "Knowledge Base" / "Notes" / "Insights"
    notes.mkdir(parents=True, exist_ok=True)

    def write(name: str, kind: str, units: list[str]) -> None:
        identity = uuid.uuid5(uuid.NAMESPACE_URL, name)
        (notes / f"{name}.md").write_text(
            f"---\ntype: {kind}\nexomem_id: {identity}\nupdated: 2026-01-01\n---\n# {name}\n\n" + "\n".join(units) + "\n",
            encoding="utf-8",
        )

    hubs, points, links = 3, 40, 8
    for hub in range(hubs):
        write(f"hub-{hub}", "insight", [f"- [claim] hub {hub} point {unit} ^u{unit}" for unit in range(points)])
    for note in range(30):
        write(f"note-{note}", "experiment" if note % 5 == 0 else "insight", [
            # Every second link names one unit of the hub, the others the hub itself.
            f"- [claim] reading {note} {link} [[hub-{(note + link) % hubs}{f'#u{(note + link) % points}' if link % 2 else ''}]] ^u{link}"
            for link in range(links)
        ])

    def run(budget: request_budget.RequestBudget) -> audit_module.AuditReport:
        with library_scope():
            return audit_module.audit(
                vault, categories=["artifact_role_promotion", "tag_inconsistency"], today=TODAY, budget=budget,
            )

    # Only one hub fits at a time, so a link must not need its hub's rows again.
    monkeypatch.setattr(artifact_role_state, "_UNPACKED_ROWS", points)
    whole = run(request_budget.RequestBudget(seconds=600))
    held = sum(len(page["units"]) for page in whole.role_state["pages"].values())
    assert held > hubs * points

    budget = request_budget.RequestBudget(seconds=600)
    read, made, rows = artifact_role_state._PackedPages.__getitem__, {}, 0

    def counted(self, path):
        nonlocal rows
        page = read(self, path)
        if id(page["units"]) not in made:  # Unpacked by this read: the rows of an earlier read are kept in `made`.
            made[id(page["units"])] = page["units"]
            rows += len(page["units"])
            if rows > 4 * held:
                request_budget.current().deadline = 0
        return page

    monkeypatch.setattr(artifact_role_state._PackedPages, "__getitem__", counted)
    report = run(budget)
    assert not budget.truncated and not budget.skipped
    assert report.metadata["coverage"]["complete"]
    assert report.as_dict() == whole.as_dict()
    assert 0 < rows <= 4 * held


def test_a_link_to_a_whole_page_unpacks_no_units(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _varied(vault)
    with library_scope():
        index = audit_module.audit(vault, categories=["artifact_role_promotion"], today=TODAY).role_state
    plain = {**index, "pages": dict(index["pages"])}
    path = next(iter(plain["pages"]))

    def forbidden(self, path):
        pytest.fail(f"unpacked the units of {path}")

    monkeypatch.setattr(artifact_role_state._PackedPages, "__getitem__", forbidden)
    link = path.removesuffix(".md")
    assert artifact_role_state._target(index, link, path) == artifact_role_state._target(plain, link, path)


def test_a_link_to_a_unit_gives_the_same_answer_from_packed_and_plain_rows() -> None:
    def row(ref: str, anchor: str | None, valid: bool = True) -> dict:
        return {"ref": ref, "unit": {"anchor": anchor}, "valid": valid}

    pages = {
        "a.md": [
            row("page-a#one", "first"), row("page-a#two", "second", valid=False), row("page-a#three", None),
            # A name that two units claim, one by its ref and one by its anchor, names neither.
            row("page-a#four", "one-of-two"), row("page-a#one-of-two", None),
            row("page-a#five", "twice"), row("page-a#six", "twice"),
            row("page-a#same", "same"), row("no-mark", "^odd"), row("other#seven", ""),
        ],
        "b.md": [],
    }
    plain = {path: {"units": rows, "kind_traits": {}} for path, rows in pages.items()}
    packed = artifact_role_state._PackedPages()
    packed.update(plain)
    aliases = {"a": ["a.md"], "b": ["b.md"]}
    names = {part for rows in pages.values() for r in rows for part in (r["ref"].rpartition("#")[2], r["unit"]["anchor"])}
    answers = []
    for name in sorted(names - {None}) + ["absent", "x#one"]:
        for link in (f"[[a#{name}]]", f"a#^{name}", f"b#{name}|label"):
            wanted = artifact_role_state._target({"pages": plain, "aliases": aliases}, link, "b.md")
            assert artifact_role_state._target({"pages": packed, "aliases": aliases}, link, "b.md") == wanted, link
            answers.append(wanted)
    assert ("a.md", "page-a#one") in answers and ("a.md", "no-mark") in answers and None in answers
    # A changed page answers with its new units.
    packed["a.md"] = {"units": [row("page-a#new", "first")], "kind_traits": {}}
    assert packed.unit_ref("a.md", "^first") == "page-a#new" and packed.unit_ref("a.md", "one") is None


def test_a_trial_page_reads_each_linking_page_once_for_all_its_candidates(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairs, linking = 12, 5
    trial = "Notes/Experiments/bench"
    _write(
        vault, f"{trial}.md",
        f"type: experiment\nexomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, trial)}\ntitle: Bench\nstatus: active\n"
        "started: 2025-01-01\nduration: 14d\nupdated: 2025-01-01\n",
        "\n".join(
            f"- [procedure] Use this method to clamp gauge {pair} (bench {pair}) ^m{pair}\n"
            f"- [result] The gauge clamp {pair} worked well [[{trial}#^m{pair}]] (bench {pair}) ^r{pair}"
            for pair in range(pairs)
        ) + "\n",
    )
    for note in range(linking):
        name = f"Notes/Insights/reader-{note}"
        _write(
            vault, f"{name}.md",
            f"type: insight\nexomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, name)}\ntitle: Reader {note}\nstatus: active\n"
            "updated: 2025-01-01\n",
            f"- [finding] Reading {note} of the bench [[{trial}#^r{note}]] ^u0\n",
        )
    # No two pages fit at a time, so each read of another page unpacks it.
    monkeypatch.setattr(artifact_role_state, "_UNPACKED_ROWS", 1)
    read, held, unpacked = artifact_role_state._PackedPages.__getitem__, [], []

    def counted(self, path):
        page = read(self, path)
        if not any(page is earlier for earlier in held):
            held.append(page)
            unpacked.append(path)
        return page

    monkeypatch.setattr(artifact_role_state._PackedPages, "__getitem__", counted)
    with library_scope():
        index = audit_module.audit(vault, categories=["artifact_role_promotion"], today=TODAY).role_state
    assert len(index["origins"][f"Knowledge Base/{trial}.md"]["candidates"]) >= pairs
    reads = [unpacked.count(f"Knowledge Base/Notes/Insights/reader-{note}.md") for note in range(linking)]
    # A few reads for each pass over the pages, and none more for each candidate.
    assert 0 < min(reads) and max(reads) < pairs
