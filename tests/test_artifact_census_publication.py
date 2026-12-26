"""The free-text artifact census is published, so a read request does not walk the vault.

Gating released text resolves artifact names against a census of the vault's
files. A request reads a published base plus an add-only overlay of the files
written since. These tests run the real gate against real files and count the
directory walks that the request makes.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from _hidden_by import rule_globs
from conftest import bind_root_vault, initialize_vault_state_offline

from evermatter import (
    commands,
    create_file,
    file_watcher,
    held_fs,
    listing_cache,
    move_file,
    preserve,
    request_budget,
    reserved_paths,
)
from evermatter.cli_ops import OpError
from evermatter.file_watcher import FileWatcher
from evermatter.governance import artifact_census, egress, lifecycle, membership, policy
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope
from evermatter.vault_store.importer import Importer, ImportReport
from evermatter.writer_lease import invoke_command

KB = "Knowledge Base"
WITHHELD_DIR = f"{KB}/Notes/Patterns"
RELEASED_DIR = f"{KB}/Notes/Insights"


@pytest.fixture(autouse=True)
def _fresh_census():
    artifact_census.clear()
    yield
    artifact_census.clear()


def _withhold_from_external(vault: Path, *globs: str, ceiling: int = 0) -> None:
    governance = policy.governance_root(vault)
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    if ceiling == 0:
        globs = rule_globs(vault, *globs)
    paths = ", ".join(f'"{glob}"' for glob in globs)
    (governance / "scopes" / "withheld.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n"
        f"name: Withheld\npaths: [{paths}]\n",
        encoding="utf-8",
    )
    (governance / "rules" / "withheld.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\n'
        f"ceiling: {ceiling}\n",
        encoding="utf-8",
    )
    policy._CACHE.clear()
    membership.clear_memo()


def _gate(vault: Path, text: str) -> str:
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        return egress.redact_withheld_references(vault, text)


def _write(vault: Path, rel: str, data: bytes = b"data") -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _publish(vault: Path) -> None:
    """What the running service does: a request wants the census, then the owner builds it."""
    assert not artifact_census.request_census(vault).published
    watcher = FileWatcher(vault)
    watcher.arm_optional_recovery()
    watcher._publish_census_if_needed()
    assert artifact_census.published_view(vault) is not None


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every directory the census lists or walks from now on, as the calls that made them."""
    calls: list[str] = []
    for name in ("_walk_listings", "_list_directory"):
        real = getattr(listing_cache, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(listing_cache, name, spy)
    return calls


def test_a_service_written_artifact_is_withheld_at_once_without_the_owner(
    vault: Path, walks: list[str]
) -> None:
    """The highest-level check: the real preserve write path, no owner pass since."""
    _withhold_from_external(vault, "Notes/Patterns/**", "Evidence/**")
    _publish(vault)
    walks.clear()

    with library_scope():
        result = preserve.preserve_bytes(
            vault,
            scope="Rental",
            category="clips",
            filename="orchid-quarterly-terms.pdf",
            data=b"%PDF-1.4",
            text="terms",
        )

    bare = _gate(vault, "See orchid-quarterly-terms.pdf for the terms.")
    by_path = _gate(vault, f"See {result.path} for the terms.")
    linked = _gate(vault, f"See [[{result.path}]] for the terms.")
    for released in (bare, by_path, linked):
        assert egress.UNAVAILABLE_REFERENCE in released
        assert "orchid-quarterly-terms" not in released
    assert walks == [], "the request walked the vault although a census was published"


def test_a_service_created_text_file_is_withheld_at_once(vault: Path, walks: list[str]) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    walks.clear()

    with library_scope():
        create_file.create_file(
            vault, path=f"{WITHHELD_DIR}/orchid-service-note.txt", content="Internal note.\n"
        )

    released = _gate(vault, "See orchid-service-note.txt for the note.")
    assert egress.UNAVAILABLE_REFERENCE in released
    assert walks == []


def test_a_file_created_outside_the_service_is_withheld_after_its_event_without_a_walk(
    vault: Path, walks: list[str]
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    walks.clear()

    created = _write(vault, f"{WITHHELD_DIR}/orchid-external-memo.txt")
    FileWatcher(vault)._record(created, deleted=False)

    released = _gate(vault, "See orchid-external-memo.txt for the memo.")
    assert egress.UNAVAILABLE_REFERENCE in released
    assert "orchid-external-memo" not in released
    assert walks == []


def test_a_path_shaped_reference_to_an_unindexed_file_is_checked_on_disk(
    vault: Path, walks: list[str]
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    walks.clear()
    _write(vault, f"{WITHHELD_DIR}/orchid-direct-memo.txt")  # no event reached the watcher

    by_path = _gate(vault, f"See {WITHHELD_DIR}/orchid-direct-memo.txt for the memo.")
    by_folder_path = _gate(vault, "See Notes/Patterns/orchid-direct-memo.txt for the memo.")
    assert egress.UNAVAILABLE_REFERENCE in by_path
    assert egress.UNAVAILABLE_REFERENCE in by_folder_path
    assert "orchid-direct-memo" not in by_path + by_folder_path
    # The check found the file, so the next request resolves its bare name too.
    assert egress.UNAVAILABLE_REFERENCE in _gate(vault, "See orchid-direct-memo.txt for the memo.")
    assert walks == []


@pytest.mark.parametrize("link_suffix", [".md", ""])
def test_an_unindexed_file_that_a_wikilink_names_exactly_wins_over_a_trailing_match(
    vault: Path, link_suffix: str
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{KB}/Sources/Notes/Patterns/orchid-direct-memo.md")
    _publish(vault)
    _write(vault, f"{WITHHELD_DIR}/orchid-direct-memo.md")  # no event reached the watcher

    gated = _gate(vault, f"See [[Notes/Patterns/orchid-direct-memo{link_suffix}]] for the memo.")
    assert gated == f"See {egress.UNAVAILABLE_REFERENCE} for the memo."


def test_a_bare_wikilink_probes_a_new_root_markdown_page_before_using_a_namesake(tmp_path, monkeypatch):
    root = bind_root_vault(tmp_path / "root", monkeypatch)
    initialize_vault_state_offline(root, source="artifact census root fixture")
    _withhold_from_external(root, "Brief.md")
    _write(root, "Archive/Brief.md")
    _write(root, "Brief")
    _publish(root)
    assert _gate(root, "[[Brief]]") == "[[Brief]]"

    _write(root, "Brief.md")  # The root Markdown page wins even before the census learns about it.

    assert _gate(root, "[[Brief]]") == egress.UNAVAILABLE_REFERENCE


def test_a_partial_wikilink_cannot_miss_a_withheld_page_with_an_equivalent_unicode_name(vault: Path) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/Cafe\u0301.md")
    _write(vault, f"{KB}/Sources/Notes/Patterns/Café.md")
    _publish(vault)

    assert _gate(vault, "See [[Patterns/Café]].") == f"See {egress.UNAVAILABLE_REFERENCE}."
    assert _gate(vault, "See [[Notes/Patterns/Café]].") == f"See {egress.UNAVAILABLE_REFERENCE}."


def test_a_wikilink_in_released_text_resolves_inside_the_editors_vault(vault: Path) -> None:
    page = "Notes/Patterns/Brief.md"
    _withhold_from_external(vault, f"{KB}/{page}")
    (vault / KB / ".obsidian").mkdir(exist_ok=True)
    _write(vault, page)
    _write(vault, f"{KB}/{page}")
    _publish(vault)

    assert _gate(vault, f"See [[{page}]].") == f"See {egress.UNAVAILABLE_REFERENCE}."


def test_a_managed_relative_wikilink_keeps_both_editor_suffix_matches(vault: Path) -> None:
    tail = "Notes/Insights/Overview.md"
    managed = f"{KB}/{tail}"
    archived = f"Archive/{tail}"
    _write(vault, managed)
    _write(vault, archived)
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert set(gate.resolve(f"[[{tail}]]") or ()) == {managed, archived}
        assert gate.resolve(f"[[{managed}]]") == (managed,)


def test_a_wrapped_editor_wikilink_uses_paths_relative_to_the_editor(vault: Path) -> None:
    tail = "Notes/Insights/Overview.md"
    managed = f"{KB}/{tail}"
    archived = f"{KB}/Archive/{managed}"
    (vault / KB / ".obsidian").mkdir(exist_ok=True)
    _write(vault, managed)
    _write(vault, archived)
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert gate.resolve(f"[[{tail}]]") == (managed,)
        assert gate.resolve(f"[[{managed}]]") == (archived,)


def test_an_exact_wikilink_uses_only_the_directory_the_editor_opens(vault: Path, monkeypatch) -> None:
    sibling = KB.swapcase()
    if (vault / sibling).exists():
        pytest.skip("This filesystem treats the two directory spellings as the same name.")
    tail = "Notes/Insights/Overview.md"
    (vault / KB / ".obsidian").mkdir(exist_ok=True)
    _write(vault, f"{KB}/{tail}")
    _write(vault, f"{sibling}/{tail}")
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    probe = artifact_census._probe
    opened = []

    def record_probe(root, relative):
        opened.append(relative)
        return probe(root, relative)

    monkeypatch.setattr(artifact_census, "_probe", record_probe)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert gate.resolve(f"[[{tail}]]") == (f"{KB}/{tail}",)
    assert opened == [f"{KB}/{tail}"]


@pytest.mark.parametrize("opens_wrapper", [False, True], ids=["vault-editor", "managed-editor"])
def test_a_verified_editor_path_needs_no_second_root_probe(vault: Path, monkeypatch, opens_wrapper: bool) -> None:
    tail = "Notes/Insights/Overview.md"
    exact = f"{KB}/{tail}"
    if opens_wrapper:
        (vault / KB / ".obsidian").mkdir(exist_ok=True)
    _write(vault, exact)
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    probe = artifact_census._probe
    opened = []

    def probe_editor_file(root, relative):
        opened.append(relative)
        return probe(root, relative) if relative == exact else "unknown"

    monkeypatch.setattr(artifact_census, "_probe", probe_editor_file)
    link = f"[[{tail if opens_wrapper else exact}]]"
    assert _gate(vault, link) == link
    assert opened == [exact]


def test_a_wrapped_editor_uses_the_canonical_path_for_its_physical_folder(vault: Path, monkeypatch) -> None:
    actual = KB.swapcase()
    (vault / KB / ".obsidian").mkdir(exist_ok=True)
    _withhold_from_external(vault, "Notes/Patterns/**")
    if (vault / actual).exists():
        temporary = vault / "temporary-wrapper"
        (vault / KB).rename(temporary).rename(vault / actual)
    tail = "Notes/Insights/Overview.md"
    _write(vault, f"{actual}/{tail}")
    _write(vault, f"Archive/{tail}")
    _publish(vault)
    if not (vault / KB / tail).exists():
        with held_fs.acquire(vault).require() as fs:
            backend = type(fs)
        open_parent = backend.parent

        def case_insensitive_open(fs, relative, **options):
            return open_parent(fs, actual if relative == KB else relative, **options)

        monkeypatch.setattr(backend, "parent", case_insensitive_open)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert gate.resolve(f"[[{tail}]]") == (f"{KB}/{tail}",)
        assert gate.resolve("[[Overview]]") == (f"{KB}/{tail}",)


def test_a_published_unicode_namesake_cannot_hide_a_new_literal_wikilink_target(vault: Path) -> None:
    _withhold_from_external(vault, "Notes/Patterns/Café.md")
    existing = _write(vault, f"{WITHHELD_DIR}/Cafe\u0301.md")
    _publish(vault)
    literal = existing.with_name("Café.md")
    if literal.exists():
        pytest.skip("This filesystem treats the two spellings as the same name.")
    literal.write_bytes(b"Another page with the exact spelling.")

    assert _gate(vault, "See [[Notes/Patterns/Café]].") == f"See {egress.UNAVAILABLE_REFERENCE}."


def _case_insensitive_leaves(vault: Path, monkeypatch: pytest.MonkeyPatch, aliases: dict[str, str]) -> None:
    """Make a byte-exact volume open each alias through the same held file as its native spelling."""
    with held_fs.acquire(vault).require() as fs:
        backend = type(fs)
    original = backend.file
    names = {Path(alias).name: Path(actual).name for alias, actual in aliases.items()}

    def open_leaf(fs, parent, leaf, **options):
        return original(fs, parent, names.get(leaf, leaf), **options)

    monkeypatch.setattr(backend, "file", open_leaf)


def test_a_case_insensitive_open_keeps_one_wikilink_destination(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    actual = f"{RELEASED_DIR}/Brief.md"
    requested = f"{RELEASED_DIR}/BRIEF.md"
    _write(vault, actual)
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    if not (vault / requested).exists():
        _case_insensitive_leaves(vault, monkeypatch, {requested: actual})

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert gate.resolve(f"[[{requested}]]") == (actual,)


def test_an_unindexed_case_alias_keeps_the_held_file_spelling(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    actual = f"{RELEASED_DIR}/Brief.md"
    requested = f"{RELEASED_DIR}/BRIEF.md"
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    _write(vault, actual)
    if not (vault / requested).exists():
        _case_insensitive_leaves(vault, monkeypatch, {requested: actual})

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert gate.resolve(f"[[{requested}]]") == (actual,)
    assert artifact_census.published_view(vault).paths(held_fs.vault_name_key(requested)) == (actual,)


def test_a_case_insensitive_open_uses_the_new_spelling_after_a_rename(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    actual = f"{RELEASED_DIR}/Brief.md"
    requested = f"{RELEASED_DIR}/BRIEF.md"
    before = _write(vault, actual)
    _withhold_from_external(vault, "Notes/Insights/BRIEF.md")
    _publish(vault)
    before.rename(before.with_name("temporary-name.md")).rename(vault / requested)
    if not (vault / actual).exists():
        _case_insensitive_leaves(vault, monkeypatch, {actual: requested})

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert gate.resolve(f"[[{requested}]]") == (requested,)
        # A later gate holds both the old base and the add-only overlay.
        later = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        assert later.resolve(f"[[{requested.removeprefix(KB + '/')}]]") == (requested,)
    assert _gate(vault, f"[[{requested}]]") == egress.UNAVAILABLE_REFERENCE


def test_case_aliases_resolve_without_enumerating_their_directory(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requested = [f"{RELEASED_DIR}/BRIEF-{i}.md" for i in range(12)]
    originals = {path: f"{RELEASED_DIR}/Brief-{i}.md" for i, path in enumerate(requested)}
    for path in originals.values():
        _write(vault, path)
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    if not (vault / requested[0]).exists():
        _case_insensitive_leaves(vault, monkeypatch, originals)
    with held_fs.acquire(vault).require() as fs:
        backend = type(fs)
    iterations = 0
    original_iter = backend.iter_names

    def count_entries(fs, directory, **kwargs):
        nonlocal iterations
        iterations += 1
        yield from original_iter(fs, directory, **kwargs)

    monkeypatch.setattr(backend, "iter_names", count_entries)
    text = " ".join(f"[[{path}]]" for path in requested)
    assert _gate(vault, text) == text
    assert iterations == 0


def test_hard_linked_spellings_keep_separate_release_decisions(vault: Path) -> None:
    actual = _write(vault, f"{RELEASED_DIR}/Brief.md")
    requested = actual.with_name("BRIEF.md")
    if requested.exists():
        pytest.skip("This filesystem treats the two spellings as the same name.")
    _withhold_from_external(vault, "Notes/Insights/BRIEF.md")
    _publish(vault)
    requested.hardlink_to(actual)

    assert _gate(vault, f"[[{RELEASED_DIR}/BRIEF.md]]") == egress.UNAVAILABLE_REFERENCE


def test_published_spelling_probes_stop_at_the_read_deadline(vault: Path, monkeypatch) -> None:
    actual = f"{RELEASED_DIR}/Brief.md"
    alias = f"{RELEASED_DIR}/BRIEF.md"
    _write(vault, actual)
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    if not (vault / alias).exists():
        _case_insensitive_leaves(vault, monkeypatch, {alias: actual})
    with held_fs.acquire(vault).require() as fs:
        backend = type(fs)
    original = backend.file
    deadline = request_budget.RequestBudget(seconds=60)
    opened = []

    def expire_after_open(fs, parent, leaf, **options):
        result = original(fs, parent, leaf, **options)
        if leaf.casefold() == "brief.md":
            opened.append(leaf)
            deadline.deadline = time.monotonic()
        return result

    monkeypatch.setattr(backend, "file", expire_after_open)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        with request_budget.checking(request_budget.ReadCheckpoint(deadline)):
            with pytest.raises(request_budget.ReadBudgetExhausted):
                gate.resolve(f"[[{alias}]]")
    assert opened == ["BRIEF.md"]


def test_a_withheld_path_can_contain_an_admitted_wikilink(vault: Path) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{RELEASED_DIR}/Public.md")
    secret = f"{WITHHELD_DIR}/[[Public]].pdf"
    _write(vault, secret)
    text = f"See [[Public]] and `{secret}`."

    assert _gate(vault, text) == f"See [[Public]] and `{egress.UNAVAILABLE_REFERENCE}`."
    _publish(vault)
    assert _gate(vault, text) == f"See [[Public]] and `{egress.UNAVAILABLE_REFERENCE}`."


def test_a_partial_attachment_name_checks_the_attachment_before_a_markdown_namesake(vault: Path) -> None:
    _withhold_from_external(vault, "Sources/Papers/Brief.pdf")
    _write(vault, f"{KB}/Sources/Papers/Brief.pdf")
    _write(vault, f"{KB}/Papers/Brief.pdf.md")
    _publish(vault)

    assert _gate(vault, "[[Papers/Brief.pdf]]") == egress.UNAVAILABLE_REFERENCE
    assert _gate(vault, "[[Papers/Brief.pdf.md]]") == "[[Papers/Brief.pdf.md]]"


@pytest.mark.parametrize(("filename", "encoded"), [("Archived plan.md", "Archived%20plan.md"),
                                                   ("Archived#plan.pdf", "Archived%23plan.pdf")])
def test_an_unmatched_wikilink_redacts_a_withheld_url_encoded_path(vault: Path, filename: str, encoded: str) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/{filename}")
    _publish(vault)

    assert _gate(vault, f"See [[{WITHHELD_DIR}/{encoded}]].") == f"See {egress.UNAVAILABLE_REFERENCE}."


def test_a_released_wikilink_keeps_its_literal_page_name(vault: Path) -> None:
    _withhold_from_external(
        vault, "Notes/Insights/Stop.md", "Notes/Insights/Release Notes.md",
        "Notes/Insights/Project%20Plan.md", "Notes/Insights/Brief.pdf", "Notes/Patterns/**",
    )
    for path in (
        f"{RELEASED_DIR}/Stop!.md", f"{RELEASED_DIR}/Stop.md",
        f"{RELEASED_DIR}/Release%20Notes.md", f"{RELEASED_DIR}/Release Notes.md",
        f"{RELEASED_DIR}/Project Plan.md", f"{RELEASED_DIR}/Project%20Plan.md",
        f"{RELEASED_DIR}/Brief.md", f"{RELEASED_DIR}/Brief.pdf",
        f"{WITHHELD_DIR}/Draft.md",
    ):
        _write(vault, path)
    _publish(vault)

    assert _gate(vault, f"See [[{RELEASED_DIR}/Stop!]] and [[{RELEASED_DIR}/Release%20Notes]].") == (
        f"See [[{RELEASED_DIR}/Stop!]] and [[{RELEASED_DIR}/Release%20Notes]]."
    )
    assert _gate(vault, f"[[{RELEASED_DIR}/Project Plan.md]]") == f"[[{RELEASED_DIR}/Project Plan.md]]"
    assert _gate(vault, f"[[Brief]] and [[{RELEASED_DIR}/Brief]]") == f"[[Brief]] and [[{RELEASED_DIR}/Brief]]"
    assert _gate(vault, "[[Brief.pdf]]") == egress.UNAVAILABLE_REFERENCE
    assert _gate(vault, f"[[{RELEASED_DIR}/Stop!#{WITHHELD_DIR}/Draft.md|{WITHHELD_DIR}/Draft.md]]") == (
        f"[[{RELEASED_DIR}/Stop!#{egress.UNAVAILABLE_REFERENCE}|{egress.UNAVAILABLE_REFERENCE}]]"
    )


def test_rewriting_published_unicode_paths_does_not_spend_the_overlay(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = [_write(vault, f"{RELEASED_DIR}/Cafe\u0301-{label}.md") for label in ("one", "two")]
    _publish(vault)
    monkeypatch.setattr(artifact_census, "_OVERLAY_LIMIT", 1)

    watcher = FileWatcher(vault)
    for path in paths:
        path.write_text("# Updated\n", encoding="utf-8")
        watcher._record(path, deleted=False)

    assert artifact_census.published_view(vault) is not None


def test_a_path_shaped_reference_that_names_no_file_or_leaves_the_vault_passes_unchanged(
    vault: Path,
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    outside = vault.parent / "outside-the-vault.txt"
    outside.write_text("secret", encoding="utf-8")

    for text in (
        f"See {WITHHELD_DIR}/never-written.txt for it.",
        "See ../outside-the-vault.txt for it.",
        f"See {vault.parent}/outside-the-vault.txt for it.",
    ):
        assert _gate(vault, text) == text


def test_a_removed_name_stays_in_the_census_until_a_rebuild_proves_the_removal(
    vault: Path, walks: list[str]
) -> None:
    """The released `orchid.md` is a prefix of the withheld `orchid.md.bak`.

    Dropping the longer name at the removal event would let the shorter name
    claim the text, and the removed file's name would read as released.
    """
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{RELEASED_DIR}/orchid.md", b"# Orchid\n")
    removed = _write(vault, f"{WITHHELD_DIR}/orchid.md.bak")
    text = "See orchid.md.bak for the old copy."
    _publish(vault)
    assert egress.UNAVAILABLE_REFERENCE in _gate(vault, text)
    walks.clear()

    removed.unlink()
    FileWatcher(vault)._record(removed, deleted=True)

    held = _gate(vault, text)
    assert egress.UNAVAILABLE_REFERENCE in held
    assert "orchid.md.bak" not in held
    assert walks == []

    watcher = FileWatcher(vault)
    watcher.arm_optional_recovery()
    watcher._publish_census_if_needed()
    assert _gate(vault, text) == text, "the rebuilt base still holds the removed name"


def test_an_unpublished_census_takes_the_walk_and_is_never_empty(
    vault: Path, walks: list[str]
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-unpublished-memo.txt")

    released = _gate(vault, "See orchid-unpublished-memo.txt for the memo.")

    assert egress.UNAVAILABLE_REFERENCE in released
    assert "_walk_listings" in walks, "no census was published, yet the request did not walk"
    assert artifact_census.published_view(vault) is None


def test_a_cold_gate_obeys_its_deadline_while_indexing_pending_store_pages(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    pending = (f"{WITHHELD_DIR}/first-pending.md", f"{WITHHELD_DIR}/second-pending.md")
    monkeypatch.setattr(artifact_census, "_store_page_paths", lambda _vault: pending)
    budget = request_budget.RequestBudget(seconds=60)
    add_file = artifact_census._Tables.add_file
    indexed = []

    def add_then_expire(tables, relative):
        add_file(tables, relative)
        if relative in pending:
            indexed.append(relative)
        if relative == pending[0]:
            budget.deadline = time.monotonic()

    monkeypatch.setattr(artifact_census._Tables, "add_file", add_then_expire)

    with request_budget.checking(request_budget.ReadCheckpoint(budget, bound_disclosure=True)):
        with pytest.raises(request_budget.ReadBudgetExhausted):
            _gate(vault, "See second-pending.md.")
    assert indexed == [pending[0]]
    assert _gate(vault, "See second-pending.md.") == "See [unavailable]."


MEMO = "See orchid-unpublished-memo.txt for the memo."
#: The text of a page keeps a bare file name, whether a withheld file has that name or none does. It marks a path.
MEMO_PATH = f"See {WITHHELD_DIR}/orchid-unpublished-memo.txt for the memo."


def _dispatch(vault: Path, name: str, leaf, *, seconds_left: float, as_name: str | None = None, **arguments):
    """The command through the real dispatcher, as an external caller, with `seconds_left` on its request budget.

    A tool call binds a budget and no read checkpoint of its own, so nothing here bounds the census walk but the code
    under test."""
    command = replace(next(c for c in commands.COMMANDS if c.name == name), leaf=leaf, **({'name': as_name} if as_name else {}))
    budget = request_budget.RequestBudget(seconds=60)
    budget.deadline = time.monotonic() + seconds_left
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        token = request_budget.set_current(budget)
        try:
            return invoke_command(command, vault, **({"content": "x"} | arguments))
        finally:
            request_budget.reset_current(token)


def test_a_read_whose_cold_census_walk_outlasts_its_deadline_gets_the_fixed_budget_refusal(vault: Path) -> None:
    """The walk stops at the deadline, nothing it cut is kept as the census, and the next call walks it whole."""
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-unpublished-memo.txt")

    with pytest.raises(OpError) as refused:
        _dispatch(vault, "get", lambda *_a, **_k: MEMO_PATH, seconds_left=0)
    assert refused.value.code == "AUDIT_BUDGET_EXHAUSTED"
    assert artifact_census.published_view(vault) is None

    released = _dispatch(vault, "get", lambda *_a, **_k: MEMO_PATH, seconds_left=50)
    assert egress.UNAVAILABLE_REFERENCE in released and "orchid-unpublished-memo" not in released


def test_a_gate_whose_index_was_cut_indexes_again_instead_of_releasing_on_an_empty_census(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gate that a caller keeps using after a cut must not take its half-built index for a finished one."""
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-unpublished-memo.txt")
    budget = request_budget.RequestBudget(seconds=60)
    add_file = artifact_census._Tables.add_file

    def add_then_expire(tables, relative):
        add_file(tables, relative)
        budget.deadline = time.monotonic()

    monkeypatch.setattr(artifact_census._Tables, "add_file", add_then_expire)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        gate = egress._ArtifactReferenceGate(vault, principal=None, purpose=None)
        with request_budget.checking(request_budget.ReadCheckpoint(budget)):
            with pytest.raises(request_budget.ReadBudgetExhausted):
                gate.gate_text(MEMO)
        monkeypatch.setattr(artifact_census._Tables, "add_file", add_file)
        released = gate.gate_text(MEMO)

    assert egress.UNAVAILABLE_REFERENCE in released and "orchid-unpublished-memo" not in released


@pytest.mark.parametrize("outcome", ["returns", "raises"])
def test_a_write_past_its_deadline_still_reports_its_own_outcome_through_a_cold_census(
    vault: Path, outcome: str,
) -> None:
    """A write's reply and an error's filter are not where a cut becomes a refusal: a cut there would escape the
    dispatcher as a bare `ReadBudgetExhausted` and drop the write's outcome, committed or not."""
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-unpublished-memo.txt")

    def leaf(*_args, **_kwargs):
        if outcome == "raises":
            raise OpError("NOT_FOUND", "no page named orchid-unpublished-memo.txt")
        return MEMO_PATH

    if outcome == "returns":
        reply = _dispatch(vault, "note", leaf, seconds_left=0)
        assert egress.UNAVAILABLE_REFERENCE in reply and "orchid-unpublished-memo" not in reply
    else:
        with pytest.raises(OpError) as refused:
            _dispatch(vault, "note", leaf, seconds_left=0)
        assert refused.value.code == "NOT_FOUND"
        assert "orchid-unpublished-memo" not in str(refused.value)


def test_a_write_outside_the_writer_keeps_the_unbounded_census_walk_past_its_deadline(vault: Path) -> None:
    """A transfer cancel is counted read-only by the lease but is a write: its reply must not become the audit refusal."""
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-unpublished-memo.txt")

    reply = _dispatch(
        vault, "get", lambda *_a, **_k: MEMO_PATH, seconds_left=0, as_name="transfer_artifact", operation="cancel",
    )
    assert egress.UNAVAILABLE_REFERENCE in reply and "orchid-unpublished-memo" not in reply


def test_an_observing_store_watcher_publishes_on_demand_during_its_first_import(
    vault: Path, walks: list[str],
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-pending-import.txt")
    entered, finish = threading.Event(), threading.Event()

    class HeldImporter(Importer):
        def sweep(self, *, on_listing=None) -> ImportReport:
            entered.set()
            assert finish.wait(30)
            return ImportReport()

    watcher = FileWatcher(vault, importer=HeldImporter(vault))
    assert watcher.start()
    try:
        assert entered.wait(10)
        assert walks == []
        text = "See orchid-pending-import.txt."
        assert _gate(vault, text) == "See [unavailable]."
        assert artifact_census.published_view(vault) is None
        watcher.start_census_publisher()

        until = time.monotonic() + 10
        while artifact_census.published_view(vault) is None and time.monotonic() < until:
            time.sleep(0.01)
        assert artifact_census.published_view(vault) is not None
        assert not finish.is_set()
        walks.clear()
        assert _gate(vault, text) == "See [unavailable]."
        assert walks == []

        observer = watcher._observer
        assert observer is not None
        emitters = tuple(observer.emitters)
        assert emitters
        for emitter in emitters:
            emitter.stop()
            emitter.join(timeout=10)
        assert observer.is_alive() and watcher.promotion_observation_stamp() is None

        _write(vault, f"{WITHHELD_DIR}/orchid-after-observer-loss.txt")
        assert _gate(vault, "See orchid-after-observer-loss.txt.") == "See [unavailable]."
        assert artifact_census.published_view(vault) is None
        assert "_walk_listings" in walks
    finally:
        finish.set()
        watcher.stop()


def test_store_polling_publishes_after_an_observed_watcher_restarts(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-restart.txt")
    completed_walk, finish = threading.Event(), threading.Event()
    walk = artifact_census._walk_census

    class QuietImporter(Importer):
        def sweep(self, *, on_listing=None) -> ImportReport:
            return ImportReport()

    def held_walk(*args, **kwargs):
        result = walk(*args, **kwargs)
        if threading.current_thread() is publisher:
            completed_walk.set()
            assert finish.wait(10)
        return result

    def observer_unavailable():
        raise ImportError("fixture has no observer")

    watcher = FileWatcher(vault, importer=QuietImporter(vault))
    assert watcher.start()
    watcher.start_census_publisher()
    publisher = watcher._census_thread
    assert publisher is not None
    monkeypatch.setattr(artifact_census, "_walk_census", held_walk)
    text = "See orchid-restart.txt."
    try:
        assert _gate(vault, text) == "See [unavailable]."
        assert completed_walk.wait(10)
        watcher.stop()
        assert publisher.is_alive(), "the stop must precede the end of the held walk"
        finish.set()
        publisher.join(timeout=10)
        assert not publisher.is_alive()
        assert artifact_census.published_view(vault) is None

        monkeypatch.setattr(file_watcher, "_import_watchdog", observer_unavailable)
        watcher.arm_optional_recovery()
        assert watcher.start()
        assert watcher.wait_until_seeded(timeout=10)
        assert artifact_census.published_view(vault) is not None
        assert _gate(vault, text) == "See [unavailable]."
    finally:
        finish.set()
        watcher.stop()


def test_an_unpublished_census_redacts_a_withheld_path_that_ends_a_sentence(vault: Path) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-memo.md")

    released = _gate(vault, f"Record it in {WITHHELD_DIR}/orchid-memo.md.")

    assert released == f"Record it in {egress.UNAVAILABLE_REFERENCE}."
    assert artifact_census.published_view(vault) is None


def test_a_published_census_redacts_a_withheld_name_with_an_inner_full_stop_at_a_sentence_end(vault: Path) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/Mr. Orchid.md")
    _publish(vault)

    released = _gate(vault, "The memo is Mr. Orchid.md.")

    assert released == f"The memo is {egress.UNAVAILABLE_REFERENCE}."


def test_a_burst_of_new_files_withdraws_the_census_to_the_walk(
    vault: Path, walks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _publish(vault)
    monkeypatch.setattr(artifact_census, "_OVERLAY_LIMIT", 2)
    burst = [_write(vault, f"{WITHHELD_DIR}/orchid-burst-{n}.txt") for n in range(3)]
    watcher = FileWatcher(vault)
    for path in burst[:2]:
        watcher._record(path, deleted=False)
    assert artifact_census.published_view(vault) is not None
    watcher._record(burst[2], deleted=False)
    walks.clear()

    assert artifact_census.published_view(vault) is None
    released = _gate(vault, "See orchid-burst-2.txt for the memo.")

    assert egress.UNAVAILABLE_REFERENCE in released
    assert "_walk_listings" in walks


def test_a_burst_that_withdraws_the_census_wakes_the_publisher_at_once(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without this wake, every request walks the vault until the publisher's next reconcile interval.
    wake = threading.Event()
    artifact_census.register_demand_wake(vault, wake, lambda: True)
    _publish(vault)
    wake.clear()
    monkeypatch.setattr(artifact_census, "_OVERLAY_LIMIT", 1)

    artifact_census.note_created(
        vault, [_write(vault, f"{RELEASED_DIR}/burst-{n}.txt") for n in range(2)]
    )

    assert artifact_census.published_view(vault) is None
    assert wake.is_set()


def test_a_changed_release_decision_applies_on_the_next_request(
    vault: Path, walks: list[str]
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{WITHHELD_DIR}/orchid-decided-memo.txt")
    text = "See orchid-decided-memo.txt for the memo."
    _publish(vault)
    assert egress.UNAVAILABLE_REFERENCE in _gate(vault, text)
    base = artifact_census.published_view(vault).base

    _withhold_from_external(vault, "Notes/Elsewhere/**")

    assert _gate(vault, text) == text
    assert artifact_census.published_view(vault).base is base, "the decision change rebuilt the census"


def test_one_tombstone_set_builds_its_aliases_once_and_a_new_deletion_adds_its_own(
    vault: Path,
) -> None:
    # A restricting rule governs the page, so deleting it writes a tombstone.
    _withhold_from_external(vault, "Notes/Patterns/**", ceiling=egress.RELEASE_FLOOR)
    page = f"{WITHHELD_DIR}/orchid-deleted-page.md"
    _write(vault, page, b"# Page\n")
    first = artifact_census.tombstone_aliases(lifecycle.tombstoned_paths(vault), KB)

    assert artifact_census.tombstone_aliases(lifecycle.tombstoned_paths(vault), KB) is first
    lifecycle.begin_deletion(vault, source_rel=page, trash_rel=f"{KB}/_trash/deleted.md")
    after = artifact_census.tombstone_aliases(lifecycle.tombstoned_paths(vault), KB)
    assert after is not first
    assert page in after[0]["orchid-deleted-page.md"]


def test_a_service_rename_into_a_withheld_folder_is_withheld_at_once(
    vault: Path, walks: list[str]
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    source = f"{RELEASED_DIR}/orchid-draft-chart.pdf"
    _write(vault, source)
    _publish(vault)
    walks.clear()

    with library_scope():
        move_file.move_file(
            vault, old_path=source, new_path=f"{WITHHELD_DIR}/orchid-final-chart.pdf"
        )

    released = _gate(vault, "See orchid-final-chart.pdf for the chart.")
    assert egress.UNAVAILABLE_REFERENCE in released
    assert walks == []


def test_a_generic_directory_move_adds_the_files_it_brings_to_the_census(
    vault: Path, walks: list[str]
) -> None:
    _withhold_from_external(vault, "Notes/Patterns/**")
    _write(vault, f"{RELEASED_DIR}/Batch/orchid-batch-chart.pdf")
    _publish(vault)
    walks.clear()

    with library_scope():
        reserved_paths.move_generic_path(
            vault, f"{RELEASED_DIR}/Batch", f"{WITHHELD_DIR}/Lot", source_kind="directory"
        )

    arrived = f"{WITHHELD_DIR}/Lot/orchid-batch-chart.pdf"
    assert arrived in artifact_census.published_view(vault).paths(arrived.casefold())
    assert walks == []


@pytest.mark.parametrize("pooled", [False, True], ids=["ordinary", "pooled"])
@pytest.mark.parametrize("published", [False, True], ids=["walked", "published"])
def test_a_pooled_original_is_named_to_a_restricted_caller_exactly_as_an_ordinary_file_is(
    vault: Path, monkeypatch: pytest.MonkeyPatch, published: bool, pooled: bool
) -> None:
    """Catches a gate that judges a shared original by its companion page. A shared original keeps no file at its
    path, so its name resolved to nothing, or to the page `<name>.md`, and a scope on the original's path or suffix
    withheld an ordinary file's name but showed the pooled one's. The ordinary arm is the reference: every arm must
    redact alike. A visible original's name and a note whose name merely contains a dot stay readable."""
    from evermatter import artifact_lifecycle, original_pool

    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    if pooled:
        original_pool.enable(vault)
    _withhold_from_external(vault, "**/*.pdf")
    if published:
        _publish(vault)

    with library_scope():
        filed = preserve.preserve_bytes(
            vault, scope="Rental", category="clips", filename="orchid-quarterly-terms.pdf",
            data=b"%PDF-1.4", text="terms",
        )
        preserve.preserve_bytes(
            vault, scope="Rental", category="clips", filename="orchid-site-plan.png",
            data=b"\x89PNG\r\n\x1a\nplan", text="plan",
        )
        create_file.create_file(vault, path=f"{KB}/Notes/Scratch/orchid-roadmap.v2.md", content="Internal note.\n")
    assert (vault / filed.path).exists() is not pooled

    # The scope matches the original's own path, not its companion page `orchid-quarterly-terms.pdf.md`.
    assert _gate(vault, "See orchid-quarterly-terms.pdf for the terms.") == "See [unavailable] for the terms."
    assert _gate(vault, "See orchid-site-plan.png for the plan.") == "See orchid-site-plan.png for the plan."

    _withhold_from_external(vault, "Evidence/**", "Notes/Scratch/**")
    below = filed.path.removeprefix(f"{KB}/")
    assert _gate(vault, "See orchid-quarterly-terms.pdf for the terms.") == "See [unavailable] for the terms."
    assert _gate(vault, "See [[orchid-quarterly-terms]] for the terms.") == "See [unavailable] for the terms."
    assert _gate(vault, f"See {below} for the terms.") == "See [unavailable] for the terms."
    assert _gate(vault, "Ships as orchid-roadmap.v2 soon.") == "Ships as orchid-roadmap.v2 soon."


@pytest.mark.parametrize("published", [False, True], ids=["walked", "published"])
def test_a_suffixless_original_never_pools_so_its_name_redacts_like_any_withheld_file(
    vault: Path, monkeypatch: pytest.MonkeyPatch, published: bool
) -> None:
    """Catches a pooled suffix-less original leaking its bare name. A pool-only filing exists on disk solely as its
    companion `LICENSE.md`, which the census cannot tell from a note, so it proposed no original alias and a
    restricted caller read `LICENSE` unredacted. Such an original keeps an ordinary file, which the census lists."""
    from evermatter import artifact_lifecycle, original_pool, originals

    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    _withhold_from_external(vault, "Evidence/**")
    if published:
        _publish(vault)

    with library_scope():
        filed = preserve.preserve_bytes(
            vault, scope="Rental", category="clips", filename="LICENSE",
            data=b"the license terms", text="terms",
        )
    assert (vault / filed.path).is_file()
    assert originals.pooled(vault, filed.path) is None

    assert _gate(vault, "See LICENSE for the terms.") == "See [unavailable] for the terms."
