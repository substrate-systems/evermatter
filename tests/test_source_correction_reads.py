"""A correction decides about its own Source from that page and its cards, however many Sources are stored."""
# Imported fixtures are requested by test arguments.
# ruff: noqa: F811
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_embeddings import encoder  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401  (the store-mode vault)
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    commands,
    freshness,
    guarded_notes,
    memory_refs,
    move_file,
    request_budget,
    schema,
    semantic_contract,
    source_capture,
    source_corrections,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance import egress, membership, policy, principal
from evermatter.init import init_vault
from evermatter.vault_store import read, write

SOURCES = "Knowledge Base/Sources/Sessions"
SURVEYS = "Knowledge Base/Evidence/Harbour/surveys"
LEDGER = f"{SOURCES}/pier-ledger.md"
SUCCESSOR = f"{SOURCES}/pier-ledger-corrected.md"
ARCHIVED = f"{SOURCES}/_archive/pier-ledger-corrected.md"
SCOPE, RULE = "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FAW"
GENERIC = "SOURCE_UNAVAILABLE: supersedes names no Source this connection can correct"

Pages = dict[str, bytes]
Put = Callable[[Mapping[str, bytes]], None]


def _identity(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def _source(number: int, title: str = "Pier ledger") -> bytes:
    return (
        f"---\ntype: source\nsource_type: session\nexomem_id: {_identity(number)}\ntitle: {title}\n"
        f"created: 2026-01-01\nupdated: 2026-01-01\n---\n\n# {title}\n\nEntry {number} of the invented ledger.\n"
    ).encode()


def _card(number: int, original: str, data: bytes) -> bytes:
    """The page that binds `data` as the original stored at `original`."""
    digest, name = hashlib.sha256(data).hexdigest(), original.rsplit("/", 1)[1]
    return (
        f"---\ntype: source\nsource_type: evidence\nexomem_id: {_identity(number)}\ntitle: Card of {name}\n"
        f"created: 2026-01-01\nupdated: 2026-01-01\nevidence_file: {original}\n"
        f"binary_sha256: {digest}\nbinary_size: {len(data)}\noriginal_filename: {name}\n"
        "governance_companion:\n  version: 1\n  state: classified\n  artifact_class: binary\n"
        f"  artifact_path: {original}\n  artifact_sha256: {digest}\n  artifact_size: {len(data)}\n"
        "  semantics:\n    projects: []\n    tags: []\n    types: []\n    classes: []\n---\n\n# Card\n"
    ).encode()


def _notes(original: str) -> str:
    return original.removesuffix(".md") + "-notes.md"


def _before_the_rename(original: str) -> str:
    """The path that a card still records after its folder changed one letter's case outside a governed move."""
    return original.replace("/surveys/", "/Surveys/").replace("/Sessions/", "/sessions/")


def _pair(number: int, original: str, *, outdated: bool = False) -> Pages:
    data = f"---\nexomem_id: {_identity(number)}\ntags: [sealed]\n---\n# Survey {number}\n\nThe invented pier was measured.\n".encode()
    recorded = _before_the_rename(original) if outdated else original
    return {original: data, _notes(original): _card(number + 100_000, recorded, data)}


def _stock(pages: int, *, outdated: bool = True) -> Pages:
    """At least `pages` other raw pages, half of them pairs of a card and its original, one card outdated."""
    stock: Pages = {}
    number = 1000
    while len(stock) < pages:
        stock[f"{SOURCES}/entry-{number}.md"] = _source(number, f"Entry {number}")
        stock[f"{SURVEYS}/entry-{number + 1}.md"] = _source(number + 1, f"Survey entry {number + 1}")
        stock |= _pair(number + 2, f"{SURVEYS}/survey-{number}.md", outdated=outdated and number == 1000)
        number += 3
    return stock


def _bulk_store(root: Path, connection: sqlite3.Connection, pages: Mapping[str, bytes]) -> None:
    """The pages with their identity rows, as one transaction leaves them once their rows are derived."""
    connection.executemany(
        "INSERT INTO store_pages(path, body, sha256, size, frontmatter_json, revision, mtime_ns) "
        "VALUES (?, ?, ?, ?, ?, 1, 1)",
        ((path, data, hashlib.sha256(data).hexdigest(), len(data), write.frontmatter_json(data))
         for path, data in pages.items()),
    )
    connection.executemany(
        "INSERT INTO identities(path, exomem_id, raw_id, source_hash, status) VALUES (?, ?, ?, ?, ?)",
        filter(None, (memory_refs.identity_row(root, path, data) for path, data in pages.items())),
    )


@pytest.fixture(params=["file", "store"])
def mode(request: pytest.FixtureRequest) -> str:
    if request.param == "store" and sys.platform != "linux":
        pytest.skip("The offline-owner lease is Linux-only")
    return request.param


@pytest.fixture
def root(mode: str, request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    if mode == "store":
        served_root = request.getfixturevalue("served")
        request.getfixturevalue("encoder")
        return served_root
    request.getfixturevalue("corpus_cache_on")
    vault_root = tmp_path / "file-vault"
    init_vault(vault_root)
    return vault_root


@pytest.fixture
def put(root: Path, mode: str, request: pytest.FixtureRequest) -> Put:
    """Store pages in one step and make the index of identities current, as a running service keeps it."""

    def stored_pages(pages: Mapping[str, bytes]) -> None:
        with request.getfixturevalue("writer").handle.transaction() as tx:
            _bulk_store(root, tx, pages)

    def files(pages: Mapping[str, bytes]) -> None:
        for path, data in pages.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(data)
        freshness.rebaseline(root)
        semantic_contract.build_corpus_context(root)
        assert semantic_contract.current_reference_identity_snapshot(root) is not None

    return stored_pages if mode == "store" else files


def _correction(path: str, data: bytes) -> dict[str, str]:
    return {"supersedes": path, "expected_hash": vault_module.content_hash(data.decode()), "reason": "A wrong figure"}


def _correct(root: Path, path: str, data: bytes, title: str = "Pier ledger, corrected") -> dict:
    return commands.op_capture_source(
        root, schema.load_source_schema(root), title=title, source_kind="session",
        content="The corrected entry of the invented ledger.", correction=_correction(path, data),
    )


def _keep_file(root: Path, path: str, data: bytes) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(data)


def _correct_metadata(root: Path, path: str, data: bytes) -> dict:
    return commands.op_capture_source(
        root, schema.load_source_schema(root), title="Pier survey", source_kind="session",
        correction=_correction(path, data),
    )


def _withhold_unless(monkeypatch: pytest.MonkeyPatch, released: Callable[[str], bool]) -> None:
    """A restricted caller to whom the policy releases only what `released` says."""
    monkeypatch.setattr(egress, "caller_restricted", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(source_corrections, "_authorizer", lambda _root: released)


def _seal(root: Path, scope: str) -> None:
    """A policy scope that withholds what it selects from every audience but the owner."""
    governance = vault_module.kb_root(root) / "_Governance"
    for folder, text in (
        ("scopes", f"governance_version: 1\nid: {SCOPE}\nname: Sealed\n{scope}\n"),
        ("rules", f'governance_version: 1\nid: {RULE}\nscope_ids: ["{SCOPE}"]\naudience: external\nceiling: 0\n'),
    ):
        (governance / folder).mkdir(parents=True, exist_ok=True)
        (governance / folder / "sealed.yaml").write_text(text)
    _forget_policy()


def _forget_policy() -> None:
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()


@contextmanager
def _bodies_read(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The raw pages whose bytes were read, from the store or from a file, once for each read."""
    lanes = tuple(f"Knowledge Base/{lane}/" for lane in vault_module.APPEND_ONLY_KB_SUBPATHS)
    seen: list[str] = []
    # A graph rebuild that a new vault owes runs on its own thread, and no correction waits for it.
    counting = {threading.get_ident()}

    def note(path: str) -> None:
        if threading.get_ident() in counting and path.startswith(lanes) and path.endswith(".md"):
            seen.append(path)

    def opened(event: str, arguments: tuple) -> None:
        if event == "open" and isinstance(arguments[0], (str, Path)):
            name = str(arguments[0])
            # A guarded read opens a name below a folder handle: any Markdown name counts.
            if threading.get_ident() in counting and name.endswith(".md") and not name.startswith("/"):
                seen.append(name)
            elif name.startswith(f"{root}/"):
                note(name.removeprefix(f"{root}/"))

    real_page, real_bodies, real_sources = (
        read.StoreSnapshot.page, read.StoreSnapshot.iter_bodies, read.StoreSnapshot.page_sources,
    )

    def page(view, rel):  # noqa: ANN001, ANN202
        found = real_page(view, rel)
        if found is not None:
            note(rel)
        return found

    def iter_bodies(view, rels):  # noqa: ANN001, ANN202
        for path, body in real_bodies(view, rels):
            note(path)
            yield path, body

    def page_sources(view):  # noqa: ANN001, ANN202
        for found in real_sources(view):
            note(found.meta.path)
            yield found

    with monkeypatch.context() as patched:
        patched.setattr(read.StoreSnapshot, "page", page)
        patched.setattr(read.StoreSnapshot, "iter_bodies", iter_bodies)
        patched.setattr(read.StoreSnapshot, "page_sources", page_sources)
        sys.addaudithook(opened)
        try:
            yield seen
        finally:
            counting.clear()


@pytest.mark.parametrize("size", [20, 200])
def test_a_correction_reads_no_other_source(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    put({LEDGER: _source(1), **_stock(size, outdated=False)})

    with _bodies_read(root, monkeypatch) as seen:
        plan = source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))

    assert plan.old_path == LEDGER
    assert seen and {name.rsplit("/", 1)[-1] for name in seen} == {"pier-ledger.md"}


def _reads_beside(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, sizes: tuple[int, int]
) -> tuple[list[str], list[str]]:
    """The raw pages that one whole correction reads beside each number of other raw pages."""
    ledgers = {f"{SOURCES}/{name}-ledger.md": _source(number, f"{name.capitalize()} ledger")
               for number, name in enumerate(("first", "small", "large"), start=1)}
    stock: Pages = {}
    put(ledgers)
    counted = []
    for size, (path, data) in zip((0, *sizes), ledgers.items(), strict=True):
        added = {page: body for page, body in _stock(size).items() if page not in stock}
        stock |= added
        put(added)
        with _bodies_read(root, monkeypatch) as seen:
            title = f"Corrected {path.rsplit('/', 1)[1].removesuffix('.md')}"
            corrected = _correct(root, path, data, title)["source"]["ref"]
        assert source_corrections.resolve_current(root, path).selected_ref == corrected
        assert not {name.rsplit("/", 1)[-1] for name in seen} & {name.rsplit("/", 1)[-1] for name in stock}
        counted.append(seen)
    # The first correction only warms what the later two share.
    return counted[1], counted[2]


def test_a_whole_correction_reads_as_much_beside_many_sources_as_beside_few(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    few, many = _reads_beside(root, put, monkeypatch, (20, 220))
    assert few and len(many) == len(few)


@pytest.mark.parametrize("mode", ["store"], indirect=True)
def test_a_correction_beside_a_full_size_vault_reads_as_much_as_beside_a_small_one(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    few, many = _reads_beside(root, put, monkeypatch, (20, 21_000))
    with read.snapshot(root) as view:
        assert sum(1 for _page in view.pages("Knowledge Base/")) > 21_000
    assert few and len(many) == len(few)


@pytest.mark.parametrize("damage", ["outdated", "malformed", "original gone", "original changed"])
def test_a_card_of_another_page_never_refuses_a_correction(root: Path, put: Put, damage: str) -> None:
    survey = f"{SURVEYS}/survey.md"
    pages = _pair(5, survey, outdated=damage == "outdated")
    if damage == "malformed":
        pages[_notes(survey)] = b"---\ntype: source\ntitle: [\n---\n# Card\n"
    elif damage == "original gone":
        del pages[survey]
    elif damage == "original changed":
        pages[survey] += b"A later line.\n"
    put({LEDGER: _source(1), **pages})

    corrected = _correct(root, LEDGER, _source(1))["source"]

    assert source_corrections.resolve_current(root, LEDGER).selected_ref == corrected["ref"]


def test_an_original_that_its_card_binds_is_no_source_to_correct(root: Path, put: Put) -> None:
    data = _source(1)
    put({LEDGER: data, _notes(LEDGER): _card(2, LEDGER, data)})
    with pytest.raises(source_corrections.SourceCorrectionUnavailable, match=GENERIC):
        source_corrections.prepare_correction(root, _correction(LEDGER, data))


def test_a_page_at_a_cards_name_that_binds_nothing_does_not_refuse(root: Path, put: Put) -> None:
    put({LEDGER: _source(1), _notes(LEDGER): _source(2, "Notes on the ledger")})
    assert source_corrections.prepare_correction(root, _correction(LEDGER, _source(1))).old_path == LEDGER


def test_a_card_that_is_itself_an_original_binds_nothing(root: Path, put: Put) -> None:
    # The card's own bytes were captured as an original, so what they declare has no authority.
    data = _source(1)
    inner = _card(2, LEDGER, data)
    put({LEDGER: data, _notes(LEDGER): inner, _notes(_notes(LEDGER)): _card(3, _notes(LEDGER), inner)})
    assert source_corrections.prepare_correction(root, _correction(LEDGER, data)).old_path == LEDGER


def test_an_outdated_card_of_this_page_refuses_and_says_what_to_change(root: Path, put: Put) -> None:
    data = _source(1)
    put({LEDGER: data, _notes(LEDGER): _card(2, _before_the_rename(LEDGER), data)})
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: nothing was saved") as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, data))
    said = str(caught.value)
    assert all(part in said for part in (
        _notes(LEDGER), "evidence_file", "governance_companion.artifact_path", repr(LEDGER), "send the correction again"))


@pytest.mark.parametrize("damage", ["malformed", "changed"])
def test_a_damaged_card_of_this_page_refuses_and_names_the_card(root: Path, put: Put, damage: str) -> None:
    card = _card(2, LEDGER, b"other bytes") if damage == "changed" else b"---\ntype: source\ntitle: [\n---\n# Card\n"
    put({LEDGER: _source(1), _notes(LEDGER): card})
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: nothing was saved") as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))
    assert _notes(LEDGER) in str(caught.value) and "artifact_path in that card" not in str(caught.value)


def test_the_card_page_of_a_moved_original_refuses_and_says_what_to_change(root: Path, put: Put) -> None:
    survey = f"{SOURCES}/survey.md"
    pages = _pair(5, survey, outdated=True)
    put(pages)
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        source_corrections.prepare_correction(root, _correction(_notes(survey), pages[_notes(survey)]))
    assert repr(survey) in str(caught.value)


@pytest.mark.parametrize("name", ["survey.yaml", "survey.pdf"])
def test_a_metadata_only_correction_of_a_moved_file_says_that_its_card_is_outdated(
    root: Path, put: Put, name: str
) -> None:
    original = f"{SOURCES}/{name}"
    data = _card(5, _before_the_rename(original), b"measured")
    put({f"{original}.md": data})
    _keep_file(root, original, b"measured")
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        _correct_metadata(root, f"{original}.md", data)
    assert repr(original) in str(caught.value) and "evidence_file" in str(caught.value)


@pytest.mark.parametrize("beside", ["nothing", "other bytes", "withheld"])
def test_a_card_that_moved_without_its_file_is_never_told_to_name_its_own_folder(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, beside: str
) -> None:
    original = f"{SOURCES}/survey.pdf"
    data = _card(5, _before_the_rename(original), b"measured")
    put({f"{original}.md": data})
    if beside != "nothing":
        _keep_file(root, original, b"measured" if beside == "withheld" else b"another file")
    if beside == "withheld":
        _withhold_unless(monkeypatch, lambda path: path != original)
    with pytest.raises(ValueError, match="^SOURCE_CORRECTION_CONTENT_REQUIRED: ") as caught:
        _correct_metadata(root, f"{original}.md", data)
    assert original not in str(caught.value)


@pytest.mark.parametrize("beside", ["nothing", "other bytes"])
def test_the_card_of_a_markdown_original_that_is_not_beside_it_keeps_its_path(
    root: Path, put: Put, beside: str
) -> None:
    survey = f"{SOURCES}/survey.md"
    pages = _pair(5, survey, outdated=True)
    if beside == "nothing":
        del pages[survey]
    else:
        pages[survey] += b"A later line.\n"
    put(pages)
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        source_corrections.prepare_correction(root, _correction(_notes(survey), pages[_notes(survey)]))
    assert repr(_before_the_rename(survey)) in str(caught.value)
    assert "sets evidence_file" not in str(caught.value) and survey not in str(caught.value)


def test_a_withheld_original_beside_its_outdated_card_is_not_told(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing stands where the card says, so no release can be decided there and a restricted caller hears nothing.
    survey = f"{SOURCES}/survey.md"
    pages = _pair(5, survey, outdated=True)
    put(pages)
    _withhold_unless(monkeypatch, lambda path: path != survey)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable, match=GENERIC):
        source_corrections.prepare_correction(root, _correction(_notes(survey), pages[_notes(survey)]))


@pytest.mark.parametrize("withheld", ["the card", "the page"])
def test_a_withheld_page_is_never_named(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, withheld: str
) -> None:
    data = _source(1)
    put({LEDGER: data, _notes(LEDGER): _card(2, _before_the_rename(LEDGER), data)})
    hidden = _notes(LEDGER) if withheld == "the card" else LEDGER
    _withhold_unless(monkeypatch, lambda path: path != hidden)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable) as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, data))
    with pytest.raises(source_corrections.SourceCorrectionUnavailable) as absent:
        source_corrections.prepare_correction(root, _correction(f"{SOURCES}/no-such-page.md", data))
    assert str(caught.value) == str(absent.value) == source_corrections._NAMES_NO_SOURCE


def _refusals_of_a_card(root: Path, put: Put, name: str, number: int) -> dict[str, str]:
    """What a correction of a card answers for its changed and for its missing original, the names made equal."""
    said = {}
    for step, state in enumerate(("changed", "missing")):
        survey = f"{SOURCES}/{name}-{state}.md"
        pages = _pair(number + step, survey)
        if state == "changed":
            pages[survey] += b"A later line.\n"
        else:
            del pages[survey]
        put(pages)
        with pytest.raises(ValueError) as caught:
            source_corrections.prepare_correction(root, _correction(_notes(survey), pages[_notes(survey)]))
        said[state] = f"{type(caught.value).__name__}: {caught.value}".replace(state, "STATE")
    return said


def test_a_withheld_original_reads_alike_changed_and_missing(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    _withhold_unless(monkeypatch, lambda path: path.endswith("-notes.md"))
    said = _refusals_of_a_card(root, put, "survey", 5)
    assert said["changed"] == said["missing"] == f"SourceCorrectionUnavailable: {source_corrections._NAMES_NO_SOURCE}"


def test_a_readable_original_that_changed_or_is_gone_names_its_card(root: Path, put: Put) -> None:
    said = _refusals_of_a_card(root, put, "survey", 5)
    assert said["changed"] == said["missing"]
    assert said["changed"].startswith("SourceCardRefusal: SOURCE_CARD_OUTDATED: ")
    assert repr(f"{SOURCES}/survey-STATE.md") in said["changed"]


@pytest.mark.parametrize("scope", ['paths: ["Sources/Sessions/survey-changed.md", "Sources/Sessions/survey-missing.md"]',
                                   'tags: ["sealed"]',
                                   f'refs: ["exomem://memory/{_identity(5)}", "exomem://memory/{_identity(6)}"]'])
def test_a_policy_that_withholds_the_original_tells_nothing_of_it(root: Path, put: Put, scope: str) -> None:
    _seal(root, scope)
    with principal.request_scope(principal.RequestPrincipal(audience_id="external", surface="mcp")):
        said = _refusals_of_a_card(root, put, "survey", 5)
    assert said["changed"] == said["missing"] == f"SourceCorrectionUnavailable: {source_corrections._NAMES_NO_SOURCE}"


def test_two_sources_with_one_identity_refuse_a_correction(root: Path, put: Put) -> None:
    copy = f"{SURVEYS}/copy.md"
    put({LEDGER: _source(1), copy: _source(1), **_stock(20)})
    with pytest.raises(ValueError, match="^SOURCE_ID_SHARED: nothing was saved") as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))
    assert repr(copy) in str(caught.value)


def test_a_withheld_second_holder_of_an_identity_is_not_told(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = f"{SURVEYS}/copy.md"
    put({LEDGER: _source(1), copy: _source(1)})
    _withhold_unless(monkeypatch, lambda path: path != copy)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable) as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))
    assert str(caught.value) == source_corrections._NAMES_NO_SOURCE


@pytest.mark.parametrize("outdated", [False, True])
def test_a_kept_copy_of_a_source_does_not_hold_its_identity(root: Path, put: Put, outdated: bool) -> None:
    # The copy is an original: its card records its bytes, also while the card names the folder before a rename.
    copy = f"{SURVEYS}/copy.md"
    recorded = _before_the_rename(copy) if outdated else copy
    put({LEDGER: _source(1), copy: _source(1), _notes(copy): _card(2, recorded, _source(1))})
    assert source_corrections.prepare_correction(root, _correction(LEDGER, _source(1))).old_path == LEDGER


def test_a_lookup_that_did_not_finish_says_so(root: Path, put: Put, monkeypatch: pytest.MonkeyPatch) -> None:
    put({LEDGER: _source(1)})

    def unfinished(*_args: object) -> None:
        raise source_capture.SourceCaptureError(source_capture.LOOKUP_INCOMPLETE)

    monkeypatch.setattr(source_capture, "raw_page_standing", unfinished)
    with pytest.raises(ValueError, match="^SOURCE_LOOKUP_INCOMPLETE: nothing was saved.*send the same correction again"):
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))


@pytest.mark.parametrize("error", [
    sqlite3.DatabaseError("disk image is malformed"), connection.CollectionStoreError("COLLECTION_STORE_CORRUPT", "damaged"),
])
def test_an_index_that_fails_ends_in_a_coded_refusal(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    _replaced(root, put, f"{SURVEYS}/pier-ledger-corrected.md")
    put({f"{SOURCES}/other.md": _source(3)})

    def failing(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(memory_refs, "paths_for_ids_read_only", failing)
    with pytest.raises(ValueError, match="^SOURCE_LOOKUP_INCOMPLETE: "):
        source_corrections.prepare_correction(root, _correction(f"{SOURCES}/other.md", _source(3)))
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        source_corrections.resolve_current(root, LEDGER)


def _replaced(root: Path, put: Put, stands: str, others: Mapping[str, bytes] | None = None) -> bytes:
    """LEDGER with a receipt that names its successor in Sessions, while the successor stands at `stands`."""
    successor = _source(2, "Pier ledger, corrected").replace(
        b"title:", b"supersedes: exomem://memory/" + _identity(1).encode() + b"\ntitle:", 1)
    put({LEDGER: _source(1), stands: successor, **(others or {})})
    _receipt_for(root, 1, 2, SUCCESSOR)
    return successor


def _receipt_for(root: Path, old: int, new: int, new_path: str) -> None:
    receipt = source_corrections.receipt_root(root) / f"{_identity(old)}.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps({
        "version": 1, "old_ref": memory_refs.memory_ref(_identity(old)), "new_ref": memory_refs.memory_ref(_identity(new)),
        "new_path": new_path, "expected_hash": "0" * 64, "reason": "A wrong figure",
        "timestamp": "2026-01-02T00:00:00+00:00",
    }))


def test_a_moved_successor_is_found_beside_an_outdated_card(root: Path, put: Put) -> None:
    moved = f"{SURVEYS}/pier-ledger-corrected.md"
    _replaced(root, put, moved, _stock(20))
    assert source_corrections.resolve_current(root, LEDGER).selected_path == moved


@pytest.fixture
def archived(root: Path, put: Put) -> bytes:
    """The bytes of a successor that a person archived beside other pages, as the skill advises."""
    stock = _stock(20)
    archive = {f"{SOURCES}/_archive/old-{number}.md": _source(number) for number in range(50, 53)}
    damaged = {f"{SOURCES}/_archive/damaged.md": b"---\ntype: source\ntitle: [\n---\n"}
    data = _replaced(root, put, SUCCESSOR, {**stock, **archive, **damaged})
    _keep_file(root, SUCCESSOR, data)
    move_file.move_file(root, old_path=SUCCESSOR, new_path=ARCHIVED)
    return data


def test_an_archived_successor_still_answers_for_its_source(root: Path, archived: bytes) -> None:
    for page in (commands.op_get(root, path=LEDGER), guarded_notes.op_read_guarded_note(root, LEDGER)):
        assert page["path"] == ARCHIVED
    note = commands.op_note(
        root, content="# The pier is long\n\n## Claim\n\nThe ledger says so.\n", note_type="insight",
        title="The pier is long", sources=[LEDGER], status="draft",
    )
    assert commands.op_get(root, path=note["path"])["frontmatter"]["sources"]


def test_an_archived_successor_can_be_corrected(root: Path, archived: bytes) -> None:
    data = vault_module.served_page_bytes(root, ARCHIVED)
    corrected = _correct(root, ARCHIVED, data)["source"]
    assert source_corrections.resolve_current(root, LEDGER).selected_ref == corrected["ref"]


def test_a_second_archived_holder_refuses_the_correction_of_an_archived_source(
    root: Path, put: Put, archived: bytes
) -> None:
    copy = f"{SURVEYS}/_archive/copy.md"
    put({copy: archived})
    data = vault_module.served_page_bytes(root, ARCHIVED)
    with pytest.raises(ValueError, match="^SOURCE_ID_SHARED: ") as caught:
        source_corrections.prepare_correction(root, _correction(ARCHIVED, data))
    assert repr(copy) in str(caught.value)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        source_corrections.resolve_current(root, LEDGER)


def test_only_a_missing_answer_of_the_index_looks_into_archives(
    root: Path, archived: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _bodies_read(root, monkeypatch) as seen:
        assert source_corrections.resolve_current(root, LEDGER).selected_path == ARCHIVED
    names = {name.rsplit("/", 1)[-1] for name in seen}
    assert "pier-ledger-corrected.md" in names
    assert not any(name.startswith(("entry-", "survey-")) for name in names)

    def unwanted(*_args: object) -> None:
        raise AssertionError("the index had an answer")

    monkeypatch.setattr(source_capture, "excluded_raw_pages_holding", unwanted, raising=False)
    entry = f"{SOURCES}/entry-1000.md"
    assert source_corrections.prepare_correction(root, _correction(entry, _source(1000, "Entry 1000"))).old_path == entry


@pytest.mark.parametrize("only_evidence_file", [False, True])
@pytest.mark.parametrize("recorded", ["survey.MD", "Sessions//survey.md", "./Knowledge Base/Sources/Sessions/survey.md"])
def test_an_original_whose_card_spells_its_path_otherwise_is_no_source(
    root: Path, put: Put, recorded: str, only_evidence_file: bool
) -> None:
    survey = f"{SOURCES}/survey.md"
    data = _source(1, "Survey")
    named = {"survey.MD": f"{SOURCES}/survey.MD", "Sessions//survey.md": survey.replace("Sessions/", "Sessions//")}
    spelled = named.get(recorded, recorded)
    card = _card(5, survey, data).replace(survey.encode(), spelled.encode())
    if only_evidence_file:
        before, rest = card.split(b"governance_companion:", 1)
        card = before + b"---" + rest.split(b"---", 1)[1]
    put({survey: data, _notes(survey): card})
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        source_corrections.prepare_correction(root, _correction(survey, data))
    assert f"to {survey!r}" in str(caught.value)
    _keep_file(root, _notes(survey), card)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        source_corrections.resolve_current(root, survey)


@pytest.mark.parametrize("name", ["__exomem_raw_v1__survey-notes.md", "__exomem_raw_v1__survey.md.md"])
def test_a_protected_original_is_no_source_at_either_name_of_its_card(root: Path, put: Put, name: str) -> None:
    survey = f"{SOURCES}/__exomem_raw_v1__survey.md"
    data = _source(1, "Survey")
    card = _card(5, survey, data)
    put({survey: data, f"{SOURCES}/{name}": card})
    _keep_file(root, f"{SOURCES}/{name}", card)
    with pytest.raises(ValueError, match="^SOURCE_(CARD_OUTDATED|UNAVAILABLE): "):
        source_corrections.prepare_correction(root, _correction(survey, data))
    with pytest.raises(source_corrections.SourceCorrectionUnavailable):
        source_corrections.resolve_current(root, survey)


@pytest.mark.parametrize("length", [250, 255])
def test_a_name_too_long_to_have_a_card_can_be_corrected(root: Path, put: Put, length: int) -> None:
    path = f"{SOURCES}/{'p' * (length - 3)}.md"
    put({path: _source(1)})
    assert source_corrections.prepare_correction(root, _correction(path, _source(1))).old_path == path
    assert source_corrections.resolve_current(root, path).selected_path == path


@pytest.mark.parametrize("mode", ["file"], indirect=True)
def test_a_link_at_a_cards_name_is_named_as_the_thing_to_repair(root: Path, put: Put) -> None:
    put({LEDGER: _source(1), f"{SURVEYS}/elsewhere.md": _source(2)})
    try:
        (root / _notes(LEDGER)).symlink_to(root / f"{SURVEYS}/elsewhere.md")
    except OSError:
        pytest.skip("this system makes no symbolic links")
    with (principal.request_scope(principal.owner_principal(surface="mcp")),
          pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught):
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))
    assert repr(_notes(LEDGER)) in str(caught.value) and "link" in str(caught.value)
    with (principal.request_scope(principal.RequestPrincipal(audience_id="external", surface="mcp")),
          pytest.raises(source_corrections.SourceCorrectionUnavailable, match=GENERIC)):
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))


@pytest.mark.parametrize("scope", ['projects: ["harbour"]', 'tags: ["sealed"]', 'types: ["source"]'])
@pytest.mark.parametrize("trouble", ["outdated", "missing", "link", "moved file"])
def test_the_owner_of_a_vault_with_a_policy_hears_which_card_to_repair(
    root: Path, mode: str, put: Put, scope: str, trouble: str
) -> None:
    survey, filed = f"{SOURCES}/survey.md", f"{SOURCES}/survey.pdf"
    pages = _pair(5, survey, outdated=trouble == "outdated")
    subject, named = _notes(survey), _notes(survey)
    if trouble == "missing":
        del pages[survey]
    elif trouble == "link":
        if mode == "store":
            pytest.skip("a store holds no links")
        pages, subject, named = {LEDGER: _source(1), f"{SURVEYS}/elsewhere.md": _source(2)}, LEDGER, _notes(LEDGER)
    elif trouble == "moved file":
        subject = named = f"{filed}.md"
        pages = {subject: _card(5, _before_the_rename(filed), b"measured")}
        _keep_file(root, filed, b"measured")
    put(pages)
    if trouble == "link":
        (root / named).symlink_to(root / f"{SURVEYS}/elsewhere.md")
    _seal(root, scope)
    with (principal.request_scope(principal.owner_principal(surface="mcp")),
          pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught):
        if trouble == "moved file":
            _correct_metadata(root, subject, pages[subject])
        else:
            source_corrections.prepare_correction(root, _correction(subject, pages[subject]))
    assert repr(named) in str(caught.value)


@contextmanager
def _looks_into_archives(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every raw folder listed and archived page read from files, and every page listed from the store."""
    seen: list[str] = []
    real_walk, real_pages = os.walk, read.StoreSnapshot.pages

    def walk(top, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        for found in real_walk(top, *args, **kwargs):
            if "_Governance" not in found[0]:
                seen.append(f"folder {found[0]}")
            yield found

    def pages(view, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        for found in real_pages(view, *args, **kwargs):
            seen.append(f"row {found.path}")
            yield found

    with monkeypatch.context() as patched, _bodies_read(root, patched) as bodies:
        patched.setattr(os, "walk", walk)
        patched.setattr(read.StoreSnapshot, "pages", pages)
        yield seen
        seen.extend(f"page {name}" for name in bodies if name.rsplit("/", 1)[-1].startswith("old-"))


@pytest.mark.parametrize("restricted", [True, False])
def test_a_withheld_successor_costs_the_same_look_wherever_it_is(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, restricted: bool
) -> None:
    looks = {}
    old = {f"{SOURCES}/_archive/old-{number}.md": _source(number) for number in range(50, 53)}
    put(old)
    for step, state in enumerate(("in place", "live", "archived", "gone")):
        first, second = 100 + 2 * step, 101 + 2 * step
        ledger = f"{SOURCES}/ledger-{state}.md"
        successor = _source(second, "Corrected").replace(
            b"title:", b"supersedes: exomem://memory/" + _identity(first).encode() + b"\ntitle:", 1)
        folder = {"in place": SOURCES, "live": SURVEYS}.get(state, f"{SOURCES}/_archive")
        stands = f"{folder}/{state}-corrected.md"
        put({ledger: _source(first), **({} if state == "gone" else {stands: successor})})
        _receipt_for(root, first, second, f"{SOURCES}/{state}-corrected.md")
    if restricted:
        _withhold_unless(monkeypatch, lambda path: "corrected" not in path)
    for state in ("in place", "live", "archived", "gone"):
        with _looks_into_archives(root, monkeypatch) as seen:
            if restricted or state == "gone":
                with pytest.raises(source_corrections.SourceCorrectionUnavailable):
                    source_corrections.resolve_current(root, f"{SOURCES}/ledger-{state}.md")
            else:
                source_corrections.resolve_current(root, f"{SOURCES}/ledger-{state}.md")
        looks[state] = seen
    assert looks["archived"] and looks["archived"] == looks["gone"]
    assert looks["in place"] == looks["live"] == (looks["gone"] if restricted else [])


def test_a_look_into_archives_ends_with_the_request(
    root: Path, archived: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def spent() -> None:
        raise request_budget.ReadBudgetExhausted

    monkeypatch.setattr(request_budget, "checkpoint", spent)
    with pytest.raises(request_budget.ReadBudgetExhausted):
        source_capture.excluded_raw_pages_holding(root, {_identity(2)})


def test_an_intact_but_withheld_original_is_never_copied(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = f"{SOURCES}/survey.pdf"
    data = _card(5, original, b"measured")
    put({f"{original}.md": data})
    said = {}
    with monkeypatch.context() as patched:
        with pytest.raises(ValueError) as caught:
            _correct_metadata(root, f"{original}.md", data)
        said["missing"] = str(caught.value)
        _keep_file(root, original, b"measured")
        _withhold_unless(patched, lambda path: path != original)
        with pytest.raises(ValueError) as caught:
            _correct_metadata(root, f"{original}.md", data)
        said["withheld"] = str(caught.value)
    assert said["withheld"] == said["missing"] and said["missing"].startswith("SOURCE_ORIGINAL_CHANGED: ")
    assert "files" in _correct_metadata(root, f"{original}.md", data), "control: a readable original is reused"


def test_a_busy_store_passes_its_own_code_through(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    put({LEDGER: _source(1)})

    def busy(*_args: object, **_kwargs: object) -> None:
        raise connection.busy("The store is busy.")

    monkeypatch.setattr(memory_refs, "paths_for_ids_read_only", busy)
    with pytest.raises(OpError) as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))
    assert caught.value.code == "COLLECTION_STORE_BUSY"


def _unanswered(root: Path) -> list[str]:
    reply = commands.op_audit(root, categories=["source_correction_unanswered"], detail="full")
    return [finding["detail"] for finding in reply["findings"]]


def test_the_audit_knows_an_archived_successor_and_looks_once(
    root: Path, put: Put, archived: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _unanswered(root) == []
    looks: list[object] = []
    real = source_capture.excluded_raw_pages_holding
    monkeypatch.setattr(source_capture, "excluded_raw_pages_holding",
                        lambda *args: looks.append(args) or real(*args))
    for number in (60, 62):
        put({f"{SOURCES}/lost-{number}.md": _source(number)})
        _receipt_for(root, number, number + 1, f"{SOURCES}/never-{number}.md")
    details = _unanswered(root)
    assert len(details) == 2 and all("the replacement is gone" in detail for detail in details)
    assert len(looks) == 1, "one look for the audit, not one for each receipt"


def test_a_card_away_from_its_intact_original_is_told_to_go_back(root: Path, put: Put) -> None:
    survey = f"{SOURCES}/survey.md"
    pages = _pair(5, survey)
    moved = _notes(survey).replace("/Sessions/", "/Sessions/later/")
    put({survey: pages[survey], moved: pages[_notes(survey)]})
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        source_corrections.prepare_correction(root, _correction(moved, pages[_notes(survey)]))
    said = str(caught.value)
    assert f"moves that card to {_notes(survey)!r}" in said and "as it is now" not in said


def test_a_protected_originals_card_is_told_its_right_name(root: Path, put: Put) -> None:
    survey = f"{SOURCES}/__exomem_raw_v1__survey.md"
    data = _source(1, "Survey")
    card = _card(5, survey, data)
    put({survey: data, _notes(survey): card})
    with (principal.request_scope(principal.owner_principal(surface="mcp")),
          pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught):
        source_corrections.prepare_correction(root, _correction(_notes(survey), card))
    assert f"moves that card to {survey + '.md'!r}" in str(caught.value)


def test_a_card_with_a_broken_descriptor_is_told_which_field(root: Path, put: Put) -> None:
    survey = f"{SOURCES}/survey.md"
    pages = _pair(5, survey)
    card = pages[_notes(survey)].replace(b"state: classified", b"state: unknown")
    put({**pages, _notes(survey): card})
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        source_corrections.prepare_correction(root, _correction(_notes(survey), card))
    assert "repairs governance_companion in that card" in str(caught.value)
