"""A correction decides about its own Source from that page and its cards, however many Sources are stored."""
# Imported fixtures are requested by test arguments.
# ruff: noqa: F811
from __future__ import annotations

import hashlib
import json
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
    memory_refs,
    schema,
    semantic_contract,
    source_capture,
    source_corrections,
)
from evermatter import vault as vault_module
from evermatter.init import init_vault
from evermatter.vault_store import read, write

SOURCES = "Knowledge Base/Sources/Sessions"
SURVEYS = "Knowledge Base/Evidence/Harbour/surveys"
LEDGER = f"{SOURCES}/pier-ledger.md"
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
    data = f"# Survey {number}\n\nThe invented pier was measured.\n".encode()
    recorded = _before_the_rename(original) if outdated else original
    return {original: data, _notes(original): _card(number, recorded, data)}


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
    with pytest.raises(ValueError, match="^SOURCE_CARD_OUTDATED: ") as caught:
        commands.op_capture_source(
            root, schema.load_source_schema(root), title="Pier survey", source_kind="session",
            correction=_correction(f"{original}.md", data),
        )
    assert repr(original) in str(caught.value) and "evidence_file" in str(caught.value)


@pytest.mark.parametrize("withheld", ["the card", "the page"])
def test_a_withheld_page_is_never_named(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch, withheld: str
) -> None:
    data = _source(1)
    put({LEDGER: data, _notes(LEDGER): _card(2, _before_the_rename(LEDGER), data)})
    hidden = _notes(LEDGER) if withheld == "the card" else LEDGER
    monkeypatch.setattr(source_corrections, "_authorizer", lambda _root: lambda path: path != hidden)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable) as caught:
        source_corrections.prepare_correction(root, _correction(LEDGER, data))
    with pytest.raises(source_corrections.SourceCorrectionUnavailable) as absent:
        source_corrections.prepare_correction(root, _correction(f"{SOURCES}/no-such-page.md", data))
    assert str(caught.value) == str(absent.value) == source_corrections._NAMES_NO_SOURCE


def test_a_withheld_original_that_changed_is_not_told(
    root: Path, put: Put, monkeypatch: pytest.MonkeyPatch
) -> None:
    survey = f"{SOURCES}/survey.md"
    pages = _pair(5, survey)
    put({**pages, survey: pages[survey] + b"A later line.\n"})
    monkeypatch.setattr(source_corrections, "_authorizer", lambda _root: lambda path: path != survey)
    with pytest.raises(source_corrections.SourceCorrectionUnavailable, match=GENERIC):
        source_corrections.prepare_correction(root, _correction(_notes(survey), pages[_notes(survey)]))


def test_two_sources_with_one_identity_refuse_a_correction(root: Path, put: Put) -> None:
    put({LEDGER: _source(1), f"{SURVEYS}/copy.md": _source(1), **_stock(20)})
    with pytest.raises(source_corrections.SourceCorrectionUnavailable, match=GENERIC):
        source_corrections.prepare_correction(root, _correction(LEDGER, _source(1)))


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


def test_a_moved_successor_is_found_beside_an_outdated_card(root: Path, put: Put) -> None:
    successor, moved = _source(2, "Pier ledger, corrected"), f"{SURVEYS}/pier-ledger-corrected.md"
    put({LEDGER: _source(1), moved: successor.replace(
        b"title:", b"supersedes: exomem://memory/" + _identity(1).encode() + b"\ntitle:", 1), **_stock(20)})
    receipt = source_corrections.receipt_root(root) / f"{_identity(1)}.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps({
        "version": 1, "old_ref": memory_refs.memory_ref(_identity(1)), "new_ref": memory_refs.memory_ref(_identity(2)),
        "new_path": f"{SOURCES}/pier-ledger-corrected.md", "expected_hash": "0" * 64, "reason": "A wrong figure",
        "timestamp": "2026-01-02T00:00:00+00:00",
    }))
    assert source_corrections.resolve_current(root, LEDGER).selected_path == moved
