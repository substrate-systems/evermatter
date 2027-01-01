"""The stable-identity census walk must survive a directory that is changing.

Issue #528. `_build_identity_census` stat'd EVERY entry `os.scandir` returned
and only applied the `.md` filter afterwards. A vault's Knowledge Base root
also holds SQLite's transient sidecars — `.embeddings.sqlite-shm` and friends,
created and deleted as embedding connections open and close — so the walk was
routinely statting files it had no interest in. When one of them vanished in
the window between the listing and the stat, the `FileNotFoundError` was
escalated into `IDENTITY_CENSUS_ENTRY_UNREADABLE` and killed whatever was
building the corpus context. It failed CI's py3.11 shard 3/4 twice in a row
through `reconcile -> evaluate_posthoc_batch -> build_corpus_context -> walk`
while py3.13's identical shard passed — the signature of a race, not a defect
in the thing being measured.

The census is a snapshot, not a lock. A file that no longer exists is simply
not in it; change detection belongs to the freshness machinery. What must NOT
be relaxed is refusal on real unreadability, or on filesystem aliases.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from evermatter import activation_manifest, audit, create_file, edit, semantic_contract

KB = "Knowledge Base"
PAGE_REL = f"{KB}/Notes/Insights/page.md"
GHOST_REL = f"{KB}/Notes/Insights/ghost.md"
# The exact sidecar from the incident: SQLite drops it when the last
# connection to the embeddings database closes.
SIDECAR = ".embeddings.sqlite-shm"


def _page(title: str) -> str:
    return (
        "---\n"
        f"title: {title}\n"
        "type: insight\n"
        "status: active\n"
        "---\n\n"
        f"# {title}\n\nProse.\n"
    )


def _seed(root: Path, *extra_pages: str) -> Path:
    path = root / PAGE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_page("Page"), encoding="utf-8")
    for rel in extra_pages:
        extra = root / rel
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text(_page(Path(rel).stem), encoding="utf-8")
    return path


def _substitute(monkeypatch, name: str, answer) -> list[str]:
    """Make the walk's `lstat` of the entry called `name` return `answer(path)`, and record each such call.

    The walk lists a folder, then `lstat`s each entry that its name rule admits: this stands in for an
    entry that changed between the two.
    """
    stat_calls: list[str] = []
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):  # noqa: ANN001, ANN202
        if os.path.basename(os.fsdecode(path)) == name:
            stat_calls.append(name)
            return answer(path)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return stat_calls


def _raising(error: OSError):
    def answer(path):  # noqa: ANN001, ANN202
        raise error

    return answer


def _alias(path):  # noqa: ANN001, ANN202
    """What an `lstat` reports of a link: the entry itself, not its target."""
    return os.stat_result((stat.S_IFLNK | 0o777, *tuple(os.stat(path))[1:]))


def test_a_transient_sidecar_is_never_stat_ed(tmp_path: Path, monkeypatch) -> None:
    """The reported bug. A non-Markdown runtime sidecar is not census input,
    so the walk must filter it out BEFORE asking the filesystem about it —
    otherwise the race window exists at all."""
    _seed(tmp_path)
    (tmp_path / KB / SIDECAR).write_bytes(b"")
    stat_calls = _substitute(
        monkeypatch, SIDECAR, _raising(FileNotFoundError(2, "No such file or directory", SIDECAR))
    )

    census = semantic_contract.build_stable_identity_census(tmp_path)

    assert stat_calls == [], f"the walk stat'd a non-Markdown sidecar: {stat_calls}"
    assert PAGE_REL in {entry.path for entry in census.entries}


def test_a_markdown_page_deleted_mid_walk_is_skipped(tmp_path: Path, monkeypatch) -> None:
    """The residual race on files the census DOES care about. A page deleted
    between the listing and the stat is absent from the snapshot, not fatal to
    it."""
    _seed(tmp_path, GHOST_REL)
    stat_calls = _substitute(
        monkeypatch, "ghost.md", _raising(FileNotFoundError(2, "No such file or directory", "ghost.md"))
    )

    census = semantic_contract.build_stable_identity_census(tmp_path)

    # It was a `.md`, so the walk legitimately asked — and tolerated the answer.
    assert stat_calls == ["ghost.md"]
    paths = {entry.path for entry in census.entries}
    assert PAGE_REL in paths
    assert GHOST_REL not in paths


def test_an_unreadable_markdown_page_still_fails_closed(tmp_path: Path, monkeypatch) -> None:
    """Only deletion is tolerated. Real unreadability must still refuse to
    vouch for the tree."""
    _seed(tmp_path, GHOST_REL)
    _substitute(monkeypatch, "ghost.md", _raising(PermissionError(13, "Permission denied", "ghost.md")))

    with pytest.raises(activation_manifest.ActivationManifestError) as raised:
        semantic_contract.build_stable_identity_census(tmp_path)

    assert raised.value.code == "IDENTITY_CENSUS_ENTRY_UNREADABLE"


def _fail_read_of(monkeypatch, name: str, error: OSError) -> list[str]:
    """Refuse acquisition of one page after its stat has already passed."""
    reads: list[str] = []
    real_read_bytes = Path.read_bytes

    def read_bytes(self, *args, **kwargs):  # noqa: ANN001, ANN202
        if self.name == name:
            reads.append(self.name)
            raise error
        return real_read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return reads


def test_a_markdown_page_deleted_between_the_stat_and_the_read_is_skipped(
    tmp_path: Path, monkeypatch
) -> None:
    """The residual half of the same race, one call later.

    The stat window has tolerated this since #528. Leaving the read window
    fail-closed made the census's verdict depend on which microsecond the
    deletion landed in -- absent from the snapshot if it beat the stat, a hard
    `IDENTITY_CENSUS_PAGE_UNREADABLE` if it lost by a hair. That distinction
    describes the timing, not the vault.
    """
    _seed(tmp_path, GHOST_REL)
    reads = _fail_read_of(
        monkeypatch,
        "ghost.md",
        FileNotFoundError(2, "No such file or directory", "ghost.md"),
    )

    census = semantic_contract.build_stable_identity_census(tmp_path)

    # The page survived the stat, so the read was genuinely attempted.
    assert reads == ["ghost.md"]
    paths = {entry.path for entry in census.entries}
    assert PAGE_REL in paths
    assert GHOST_REL not in paths


def test_an_unreadable_page_still_fails_closed_at_the_read(
    tmp_path: Path, monkeypatch
) -> None:
    """Only absence is tolerated, at the read exactly as at the stat.

    A page that is present and cannot be read is a different fact from one that
    is gone: it says the tree holds something this census cannot vouch for, and
    refusing is the whole point of a fail-closed census.
    """
    _seed(tmp_path, GHOST_REL)
    _fail_read_of(
        monkeypatch,
        "ghost.md",
        PermissionError(13, "Permission denied", "ghost.md"),
    )

    with pytest.raises(activation_manifest.ActivationManifestError) as raised:
        semantic_contract.build_stable_identity_census(tmp_path)

    assert raised.value.code in {
        "IDENTITY_CENSUS_PAGE_UNREADABLE",
        "ACTIVATION_MANIFEST_PAGE_UNREADABLE",
    }


def test_a_non_markdown_alias_still_refuses_the_census(tmp_path: Path, monkeypatch) -> None:
    """Filtering before the stat must not open an alias-refusal hole.

    An aliased entry whose name is not `.md` — a symlinked subdirectory, say —
    can hide or duplicate a whole subtree. It is exactly the case the census
    refuses to vouch for, and skipping it silently would be worse than the
    race this change fixes.
    """
    _seed(tmp_path)
    (tmp_path / KB / "aliased-subtree").mkdir()
    _substitute(monkeypatch, "aliased-subtree", _alias)

    with pytest.raises(activation_manifest.ActivationManifestError) as raised:
        semantic_contract.build_stable_identity_census(tmp_path)

    assert raised.value.code == "IDENTITY_CENSUS_UNSAFE_ENTRY"


@pytest.mark.skipif(os.name == "nt", reason="exercises the POSIX probe backend")
def test_a_capability_probe_in_a_knowledge_base_directory_does_not_refuse_the_census(
    tmp_path: Path, monkeypatch
) -> None:
    """A process probes each directory it first anchors a held filesystem on.

    The probe briefly leaves symlink aliases in that directory, and the
    directory can lie inside the Knowledge Base. A note write whose census
    listed it at that moment was refused as an alias (seen in CI).
    """
    from evermatter import _held_fs_posix, held_fs

    _seed(tmp_path)
    create_alias = _held_fs_posix._symlink
    pages_beside_each_alias: list[set[str]] = []

    def census_beside_the_alias(*args, **kwargs):
        create_alias(*args, **kwargs)
        census = semantic_contract.build_stable_identity_census(tmp_path)
        pages_beside_each_alias.append({entry.path for entry in census.entries})

    monkeypatch.setattr(_held_fs_posix, "_symlink", census_beside_the_alias)
    held_fs.probe((tmp_path / PAGE_REL).parent)

    assert pages_beside_each_alias == [{PAGE_REL}, {PAGE_REL}]


# ---------------------------------------------------------------------------
# Issue #545. `_build_identity_census` walked `Knowledge Base/_trash/` like
# any canonical directory: `_IDENTITY_CENSUS_RESERVED_KB_DIRS` reserved only
# `.graph-commit-receipts`, so a malformed page trashed by `delete_file`
# escalated `vault.parse_frontmatter(strict=True)`'s failure into a
# census-fatal `ActivationManifestError` — blocking every governed write on
# the vault, not just recall of the deleted page. Trash is exempt,
# non-canonical content per the semantic-authoring contract (mirrors
# `_SEMANTIC_UNIT_EXEMPT_PARTS`'s "_trash"/"trash" pair): a deleted page's
# frontmatter must never be able to block a live write. Fixed by pruning
# `_trash`/`trash` at the KB root. A canonical page whose frontmatter does
# not parse holds the identity that its lenient read finds, or none, and the
# audit names it, so it no longer blocks writes either.
# ---------------------------------------------------------------------------

TRASH_BAD_REL = f"{KB}/_trash/2026-08-15/bad.md"
CANONICAL_BAD_REL = f"{KB}/Notes/Insights/bad.md"
TRASH_GOOD_REL = f"{KB}/_trash/2026-08-15/good.md"
# The exact defect class from the incident: an unquoted scalar value that
# itself contains a "key: value"-shaped substring collides with YAML's block
# mapping indicator and raises `ScannerError`, which `parse_frontmatter`
# reports as `INVALID_FRONTMATTER` — verbatim the code the live incident
# raised (`could not safely inspect stable identity at Knowledge
# Base/_trash/2026-08-15/145201-...md`).
_MALFORMED_FRONTMATTER = (
    "---\n"
    "title: bad\n"
    "type: insight\n"
    "status: active\n"
    "label: PR 512 - readytags: [a, b]\n"
    "---\n\n"
    "Prose.\n"
)


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_malformed_trash_page_no_longer_blocks_the_identity_census(tmp_path: Path) -> None:
    """The reported incident. A page trashed by `delete_file` with frontmatter
    that fails strict YAML must not be able to block every governed write."""
    _seed(tmp_path)
    _write(tmp_path, TRASH_BAD_REL, _MALFORMED_FRONTMATTER)

    census = semantic_contract.build_stable_identity_census(tmp_path)

    paths = {entry.path for entry in census.entries}
    assert PAGE_REL in paths
    assert TRASH_BAD_REL not in paths


def test_a_malformed_canonical_page_without_an_identity_holds_none(tmp_path: Path) -> None:
    """A canonical page whose frontmatter does not parse, and whose lenient read finds no identity key,
    is in the census with no identity, as reads see it, so it cannot block the census."""
    _seed(tmp_path)
    _write(tmp_path, CANONICAL_BAD_REL, _MALFORMED_FRONTMATTER)

    census = semantic_contract.build_stable_identity_census(tmp_path)

    held = {entry.path: entry.page_identity for entry in census.entries}
    assert held[CANONICAL_BAD_REL] is None


_HELD_ID = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"


@pytest.mark.parametrize("source", [
    f"---\ntitle: Tide\ntype: insight\nexomem_id: {_HELD_ID}\ntags: [a, b]\n---\n\n# Tide\n\nProse.\n",
    f"---\r\ntitle: Tide\r\nexomem_id: {_HELD_ID}\r\n---\r\n\r\nProse.\r\n",
    "---\nbase: &b {x: 1, y: 2}\nnote: {<<: *b, z: 3}\nwhen: 2026-01-02\n---\nProse.\n",
    "---\ntitle: twin\ntitle: twin again\n---\n\nProse.\n",
    "---\n- a list\n---\nProse.\n",
    "No header at all.\n",
])
def test_the_census_parse_gives_the_state_that_a_parse_of_its_own_gives(tmp_path: Path, source: str) -> None:
    """The corpus build parses a page's header once, for the page's identity and for its state."""
    rel = f"{KB}/Notes/Insights/Tide.md"
    _stable_id, header = semantic_contract._page_header(source)
    own = semantic_contract._parse_page_state(tmp_path, rel, source)
    assert semantic_contract._parse_page_state(tmp_path, rel, source, parsed_header=header) == own


def test_a_corpus_build_parses_the_header_of_a_page_once(tmp_path: Path, monkeypatch) -> None:
    _seed(tmp_path)
    parsed: list[str] = []
    real = semantic_contract.vault.parse_frontmatter

    def counted(text, **options):
        parsed.append(text)
        return real(text, **options)

    monkeypatch.setattr(semantic_contract.vault, "parse_frontmatter", counted)
    context = semantic_contract.build_corpus_context(tmp_path)
    assert context.pages
    for rel in context.pages:
        text = (tmp_path / rel).read_text(encoding="utf-8")
        assert parsed.count(text) == 1, rel


# A person edits a page by hand and repeats a header key. Reads keep the last value, so the page still holds its identity.
_DUPLICATED_KEY_WITH_ID = (
    "---\n"
    "title: twin\n"
    "title: twin again\n"
    f"exomem_id: {_HELD_ID}\n"
    "---\n\n"
    "Prose.\n"
)


def test_a_page_with_a_repeated_key_keeps_its_identity_and_blocks_no_other_write(vault: Path) -> None:
    """One such page once refused every save of the vault. Its identity stays taken all the same."""
    _write(vault, CANONICAL_BAD_REL, _DUPLICATED_KEY_WITH_ID)
    other = f"{KB}/Notes/Insights/autovacuum-thresholds-prevent-table-bloat.md"

    created = create_file.create_file(vault, path=f"{KB}/Notes/new.md", content="# New\n\nHello.\n")
    edited = edit.edit(vault, path=other, why="tag it", tags=["database"])

    assert created.path == f"{KB}/Notes/new.md"
    assert isinstance(edited, edit.EditResult)
    census = semantic_contract.build_stable_identity_census(vault)
    assert {entry.path: entry.page_identity for entry in census.entries}[CANONICAL_BAD_REL] == _HELD_ID
    twin = f"---\ntitle: twin\ntype: insight\nexomem_id: {_HELD_ID}\n---\n\n# Twin\n\nProse.\n"
    with pytest.raises(Exception, match="(?i)identity"):
        create_file.create_file(vault, path=f"{KB}/Notes/Insights/twin.md", content=twin)
    assert not (vault / KB / "Notes/Insights/twin.md").exists()


def test_a_write_to_the_page_with_a_repeated_key_names_the_line_to_fix(vault: Path) -> None:
    _write(vault, CANONICAL_BAD_REL, _DUPLICATED_KEY_WITH_ID)

    with pytest.raises(edit.EditError) as raised:
        edit.edit(vault, path=CANONICAL_BAD_REL, why="tag it", tags=["dog"])

    assert raised.value.code == "DUPLICATE_FRONTMATTER_KEY"
    assert "line 3" in raised.value.reason


# The reported case: an unquoted summary that holds a second ": ", on line 5 of the file.
_UNQUOTED_COLON = (
    "---\n"
    "title: Dog\n"
    "type: insight\n"
    "status: active\n"
    "summary: My own dog: a collie\n"
    "---\n\n"
    "Prose.\n"
)


def test_one_unparseable_page_no_longer_blocks_writes_to_other_pages(vault: Path) -> None:
    _write(vault, CANONICAL_BAD_REL, _UNQUOTED_COLON)
    other = f"{KB}/Notes/Insights/autovacuum-thresholds-prevent-table-bloat.md"

    created = create_file.create_file(vault, path=f"{KB}/Notes/new.md", content="# New\n\nHello.\n")
    edited = edit.edit(vault, path=other, why="tag it", tags=["database"])

    assert created.path == f"{KB}/Notes/new.md"
    assert isinstance(edited, edit.EditResult)


def test_a_write_to_the_unparseable_page_names_the_line_to_fix(vault: Path) -> None:
    _write(vault, CANONICAL_BAD_REL, _UNQUOTED_COLON)

    with pytest.raises(edit.EditError) as raised:
        edit.edit(vault, path=CANONICAL_BAD_REL, why="tag it", tags=["dog"])

    assert raised.value.code == "INVALID_FRONTMATTER"
    assert CANONICAL_BAD_REL in raised.value.reason
    assert "line 5" in raised.value.reason


@pytest.mark.parametrize(("text", "line"), [
    (_UNQUOTED_COLON, "line 5"),
    # The lenient read keeps the last copy of a repeated key, so only the strict parse that writes use finds it.
    ("---\ntitle: twin\ntitle: twin again\n---\n\nProse.\n", "line 3"),
], ids=["unquoted-colon", "repeated-key-without-an-id"])
def test_the_audit_names_the_page_that_writes_go_on_without(vault: Path, text: str, line: str) -> None:
    _write(vault, CANONICAL_BAD_REL, text)

    findings = audit.audit(vault, categories=["frontmatter_compliance"]).findings

    named = [finding for finding in findings if finding.path == CANONICAL_BAD_REL and finding.severity == "error"]
    assert len(named) == 1
    assert line in named[0].detail


def test_a_note_opening_with_a_thematic_break_does_not_block_governed_writes(vault: Path) -> None:
    """A plain note that opens with `---` and never closes it has no frontmatter;
    it must not make the identity census refuse the corpus build or an unrelated create."""
    _write(vault, f"{KB}/Notes/ruled.md", "---\nA note that opens with a thematic break.\n")

    semantic_contract.build_corpus_context(vault)
    created = create_file.create_file(
        vault, path=f"{KB}/Notes/new.md", content="# New\n\nHello.\n"
    )

    assert created.path == f"{KB}/Notes/new.md"
    assert (vault / KB / "Notes/new.md").is_file()


def test_a_well_formed_trash_page_is_absent_from_the_census_either_way(tmp_path: Path) -> None:
    """Companion guard: pruning the whole `_trash` directory means even a
    well-formed trashed page never enters the identity census — proving the
    fix is a full directory prune, not selective error-tolerance that would
    still surface valid trash entries either way (malformed or well-formed)."""
    _seed(tmp_path)
    _write(tmp_path, TRASH_GOOD_REL, _page("Good but trashed"))

    census = semantic_contract.build_stable_identity_census(tmp_path)

    paths = {entry.path for entry in census.entries}
    assert PAGE_REL in paths
    assert TRASH_GOOD_REL not in paths


def test_a_trash_page_owns_a_reference_without_joining_identity_uniqueness(
    tmp_path: Path,
) -> None:
    """`trash/` owners resolve a reference but never take part in uniqueness.

    The reference scan reads `Knowledge Base/trash/`, so its owners are kept in
    a table of their own. A well-formed id there must not make a live page's
    identity ambiguous, and a malformed trash page must not block the build.
    """
    _seed(tmp_path)
    trashed_id = "5f3c2b1a-9d4e-4f6a-8b7c-1e2d3c4b5a69"
    owner_rel = f"{KB}/trash/owner.md"
    _write(
        tmp_path,
        owner_rel,
        f"---\ntitle: Owner\ntype: insight\nexomem_id: {trashed_id}\n---\n\nProse.\n",
    )
    _write(tmp_path, f"{KB}/trash/bad.md", _MALFORMED_FRONTMATTER)

    census = semantic_contract.build_stable_identity_census(tmp_path)

    assert {entry.path: entry.page_identity for entry in census.reference_only_entries} == {
        owner_rel: trashed_id
    }
    assert owner_rel not in {entry.path for entry in census.entries}
    assert trashed_id not in census.paths_by_identity


def test_reserved_kb_dirs_prune_trash_at_the_kb_root_only(tmp_path: Path) -> None:
    """Unit-level pin on `_IDENTITY_CENSUS_RESERVED_KB_DIRS`: both spellings
    from the semantic-authoring contract's exempt-content list are reserved,
    matching `.graph-commit-receipts`'s KB-root-only, case-sensitive scope."""
    kb = tmp_path / KB
    assert semantic_contract._prune_identity_census_directory(kb, kb, "_trash")
    assert semantic_contract._prune_identity_census_directory(kb, kb, "trash")
    assert not semantic_contract._prune_identity_census_directory(kb, kb, "_Trash")
    assert not semantic_contract._prune_identity_census_directory(kb, kb, "TRASH")
    assert not semantic_contract._prune_identity_census_directory(
        kb, kb / "Notes", "_trash"
    )
