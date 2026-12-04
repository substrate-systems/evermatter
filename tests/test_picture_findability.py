"""A person finds their photos by album, folder and date words, and a note hit shows the photos it embeds.

A photo's page holds its file stem as its title and no text of its own. Its album, its folders and
its capture day sit in frontmatter. Search reads them as derived terms, a picture hit reads as a
label built from them, and a note hit, like a read of the note, points at the pictures its prose
links, decided per reader.

The photos are built through the real preserve path with invented import and capture fields, so
these tests need no image codecs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from exomem import (
    commands,
    deferred_index,
    embeddings,
    freshness,
    index_sync,
    lexstore,
    picture_terms,
    preserve,
    read_next_action,
    readiness,
    semantic_drain,
)
from exomem import find as find_module
from exomem.capture_metadata import CaptureFacts
from exomem.governance import egress, membership, policy
from exomem.governance.principal import RequestPrincipal, owner_principal, request_scope

pytestmark = pytest.mark.skipif(not lexstore.fts5_available(), reason="SQLite build lacks FTS5")

EXTERNAL = RequestPrincipal(audience_id="external", surface="mcp")
OWNER = owner_principal()


def _photo(
    vault: Path,
    name: str,
    *,
    scope: str = "Photos",
    album: str | None = None,
    collection_path: str | None = None,
    taken: str | None = None,
) -> str:
    """Store a photo and state its import and capture fields; returns its page path."""
    stored = preserve.preserve_bytes(
        vault, scope=scope, category="image", filename=name,
        data=b"\xff\xd8" + name.encode(), content_type="image/jpeg",
    )
    page = vault / stored.sidecar_path
    text = page.read_text(encoding="utf-8")
    if album is not None:
        text = text.replace(
            "---\n",
            f'---\nimported_from: "/import/{album}/{collection_path}"\n'
            f'import_collection: "{album}"\ncollection_path: "{collection_path}"\n',
            1,
        )
    if taken is not None:
        text = preserve.set_capture_fields(text, CaptureFacts(time=taken, date=taken[:10]))
    page.write_text(text, encoding="utf-8")
    return stored.sidecar_path


def _note(vault: Path, name: str, body: str) -> str:
    rel = f"Knowledge Base/{name}.md"
    (vault / rel).write_text(f"---\ntype: insight\n---\n# {name}\n\n{body}\n", encoding="utf-8")
    return rel


def _reindex(vault: Path) -> None:
    policy._CACHE.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    find_module.clear_cache()
    entries = [(str(path), freshness.stat_signature(path)) for path in vault.rglob("*.md")]
    freshness.seed(vault, "kb", entries)
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)


def _search(vault: Path, query: str, who: RequestPrincipal = OWNER) -> list[dict]:
    """The hits a search returns; an envelope that also says the index is behind still carries its hits."""
    with request_scope(who):
        answer = commands.op_find(vault, query=query, limit=10)
    return answer["hits"] if isinstance(answer, dict) else answer


def _withhold_from_external(vault: Path, glob: str, ceiling: int = 0) -> None:
    """A rule that caps every page under `glob` (relative to the Knowledge Base) at `ceiling` for `external`."""
    gov = vault / "Knowledge Base" / "_Governance"
    (gov / "scopes").mkdir(parents=True, exist_ok=True)
    (gov / "rules").mkdir(parents=True, exist_ok=True)
    (gov / "scopes" / "hidden.yaml").write_text(
        f'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nname: hidden\npaths: ["{glob}"]\n', encoding="utf-8"
    )
    (gov / "rules" / "hidden.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC2\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FC1"]\n'
        f"audience: external\nceiling: {ceiling}\n",
        encoding="utf-8",
    )


def _ready_for_pointers(vault: Path, warm_managed_cell) -> None:
    """The state a live cell serves from: a published catalogue and a resident link resolver."""
    warm_managed_cell(vault)
    # The background warm-up builds the resolver in a live process; pointers only borrow it.
    find_module._get_query_resolver(vault)  # noqa: SLF001


# --- metadata terms -------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["scan", "catalogue"])
def test_a_photo_is_found_by_its_album_and_month(vault, warm_managed_cell, route):
    page = _photo(
        vault, "20240714_180233.jpg", album="Summer trip",
        collection_path="Day 2/20240714_180233.jpg", taken="2024-07-14T18:02:33",
    )
    before = (vault / page).read_bytes()
    if route == "catalogue":
        warm_managed_cell(vault)
    else:
        _reindex(vault)

    hits = _search(vault, "summer trip July 2024")

    assert hits[0]["path"] == page
    terms = picture_terms.terms(*_frontmatter_and_path(vault, page))
    for words in ("Summer trip", "Day 2", "2024-07-14", "14 July 2024", "July 2024"):
        assert words in terms
    assert "20240714_180233" not in terms
    assert (vault / page).read_bytes() == before


def _frontmatter_and_path(vault: Path, page: str) -> tuple[dict, str]:
    from exomem import find_corpus

    parsed = find_corpus.CACHE.get(vault / page, vault)
    assert parsed is not None
    return parsed.frontmatter, parsed.rel_path


def test_an_album_recorded_on_a_second_path_counts():
    frontmatter = {
        "media_type": "image",
        "imported_from": "/import/Photos from 2024/IMG_0001.jpg",
        "import_collection": "Photos from 2024",
        "collection_path": "IMG_0001.jpg",
        "also_imported_from": [
            {"imported_from": "/import/Summer trip/IMG_0001.jpg", "import_collection": "Summer trip",
             "collection_path": "IMG_0001.jpg"},
        ],
    }

    assert "Summer trip" in picture_terms.terms(frontmatter, "Knowledge Base/Sources/Photos/IMG_0001.jpg.md")


def test_a_corrected_date_moves_the_terms(vault, warm_managed_cell):
    page = _photo(
        vault, "20240714_180233.jpg", album="Summer trip",
        collection_path="Day 2/20240714_180233.jpg", taken="2024-07-14T18:02:33",
    )
    warm_managed_cell(vault)
    assert page in [hit["path"] for hit in _search(vault, "July")]

    text = (vault / page).read_text(encoding="utf-8")
    (vault / page).write_text(
        text.replace("2024-07-14T18:02:33", "2024-08-02T10:00:00").replace('"2024-07-14"', '"2024-08-02"'),
        encoding="utf-8",
    )
    _reindex(vault)

    assert page in [hit["path"] for hit in _search(vault, "August")]
    assert page not in [hit["path"] for hit in _search(vault, "July")]


# --- labels ---------------------------------------------------------------------------------------


def test_two_photos_from_one_day_are_told_apart(vault, warm_managed_cell):
    first = _photo(
        vault, "20240714_180233.jpg", album="Summer trip",
        collection_path="Harbour/20240714_180233.jpg", taken="2024-07-14T18:02:33",
    )
    second = _photo(
        vault, "20240714_180510.jpg", album="Summer trip",
        collection_path="Harbour/20240714_180510.jpg", taken="2024-07-14T18:05:10",
    )
    warm_managed_cell(vault)

    hits = {hit["path"]: hit for hit in _search(vault, "summer trip")}

    assert hits[first]["label"] == "Summer trip · Harbour · 14 Jul 2024 18:02"
    assert hits[second]["label"] == "Summer trip · Harbour · 14 Jul 2024 18:05"
    assert hits[first]["title"] == "Evidence: 20240714_180233.jpg"
    assert hits[second]["title"] == "Evidence: 20240714_180510.jpg"


# --- pointers on note hits ------------------------------------------------------------------------


def test_a_notes_embedded_photos_ride_on_its_hit(vault, warm_managed_cell):
    first = _photo(
        vault, "20240714_180233.jpg", album="Summer trip",
        collection_path="Harbour/20240714_180233.jpg", taken="2024-07-14T18:02:33",
    )
    second = _photo(vault, "20240715_091500.jpg", album="Summer trip", collection_path="Day 3/20240715_091500.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]\n\n![[20240715_091500.jpg]]")
    _ready_for_pointers(vault, warm_managed_cell)

    hit = next(hit for hit in _search(vault, "harbour walk") if hit["path"] == note)

    assert hit["pictures"] == [
        {"path": first, "media_type": "image", "media_file": first.removesuffix(".md"),
         "label": "Summer trip · Harbour · 14 Jul 2024 18:02"},
        {"path": second, "media_type": "image", "media_file": second.removesuffix(".md"),
         "label": "Summer trip · Day 3"},
    ]


def test_a_note_past_the_pointer_budget_says_its_pictures_were_cut(vault, warm_managed_cell):
    for name in ("20240714_180233.jpg", "20240714_180500.jpg", "20240715_091500.jpg", "20240715_092000.jpg"):
        _photo(vault, name, album="Summer trip", collection_path=f"Day 2/{name}")
    _note(vault, "Harbour walk one", "Harbour walk.\n\n![[20240714_180233.jpg]]\n\n![[20240714_180500.jpg]]")
    _note(vault, "Harbour walk two", "Harbour walk.\n\n![[20240715_091500.jpg]]\n\n![[20240715_092000.jpg]]")
    _ready_for_pointers(vault, warm_managed_cell)

    notes = [hit for hit in _search(vault, "harbour walk") if hit["path"].startswith("Knowledge Base/Harbour")]

    assert sum(len(hit.get("pictures") or []) for hit in notes) == 3
    assert [hit.get("pictures_truncated", False) for hit in notes] == [False, True]


def test_a_withheld_picture_is_not_pointed_at_and_the_note_keeps_its_excerpt(vault, warm_managed_cell):
    hidden = _photo(vault, "20240714_180233.jpg", scope="Private", album="Summer trip",
                    collection_path="Day 2/20240714_180233.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]")
    _withhold_from_external(vault, "Evidence/Private/**")
    _ready_for_pointers(vault, warm_managed_cell)

    owner_hit = next(hit for hit in _search(vault, "harbour walk") if hit["path"] == note)
    external_hit = next(hit for hit in _search(vault, "harbour walk", EXTERNAL) if hit["path"] == note)

    assert [pointer["path"] for pointer in owner_hit["pictures"]] == [hidden]
    assert "pictures" not in external_hit
    assert "We walked the harbour." in external_hit["excerpt"]


def test_a_note_released_only_as_an_excerpt_points_at_no_picture(vault, warm_managed_cell):
    """Pointers come from the whole body, so a reader who gets only an excerpt must not learn its links."""
    _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]")
    _withhold_from_external(vault, "Harbour walk.md", ceiling=5)
    _ready_for_pointers(vault, warm_managed_cell)

    owner_hit = next(hit for hit in _search(vault, "harbour walk") if hit["path"] == note)
    external_hit = next(hit for hit in _search(vault, "harbour walk", EXTERNAL) if hit["path"] == note)

    assert owner_hit.get("pictures")
    assert "pictures" not in external_hit


def test_another_readers_hidden_picture_does_not_block_resolution(vault, warm_managed_cell):
    visible = _photo(vault, "IMG_0001.jpg", scope="Shared")
    _photo(vault, "IMG_0001.jpg", scope="Private")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[IMG_0001.jpg]]")
    _withhold_from_external(vault, "Evidence/Private/**")
    _ready_for_pointers(vault, warm_managed_cell)

    hit = next(hit for hit in _search(vault, "harbour walk", EXTERNAL) if hit["path"] == note)

    assert [pointer["path"] for pointer in hit["pictures"]] == [visible]


# --- pointers on a read of the note ---------------------------------------------------------------


def _read(vault: Path, note: str, who: RequestPrincipal = OWNER, **options) -> dict:
    with request_scope(who):
        return commands.op_read_memory(vault, path=note, **options)


def test_a_read_note_lists_the_released_photos_it_links_and_never_their_text(vault, warm_managed_cell):
    shown = _photo(vault, "20240714_180233.jpg", album="Summer trip",
                   collection_path="Harbour/20240714_180233.jpg", taken="2024-07-14T18:02:33")
    _photo(vault, "20240715_091500.jpg", scope="Private", album="Summer trip", collection_path="Day 3/20240715_091500.jpg")
    # The photo's own page carries a description and recognised text, which a pointer never repeats.
    with (vault / shown).open("a", encoding="utf-8") as page:
        page.write("\nA red boat at dusk. Recognised text: HARBOUR SPECIAL\n")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]\n\n![[20240715_091500.jpg]]")
    _withhold_from_external(vault, "Evidence/Private/**")
    _ready_for_pointers(vault, warm_managed_cell)

    read = _read(vault, note, EXTERNAL)

    assert read["pictures"] == [
        {"path": shown, "media_type": "image", "media_file": shown.removesuffix(".md"),
         "label": "Summer trip · Harbour · 14 Jul 2024 18:02"},
    ]
    assert "pictures_truncated" not in read and "pictures_unchecked" not in read
    assert "red boat" not in str(read["pictures"]) and "HARBOUR SPECIAL" not in str(read["pictures"])


def test_a_note_read_only_as_an_excerpt_lists_no_picture(vault, warm_managed_cell):
    """Pointers come from the whole body, so a reader who gets only an excerpt must not learn its links."""
    _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]")
    _withhold_from_external(vault, "Harbour walk.md", ceiling=5)
    _ready_for_pointers(vault, warm_managed_cell)

    owner_read = _read(vault, note)
    external_read = _read(vault, note, EXTERNAL)

    assert owner_read.get("pictures")
    assert external_read["release_level"] == egress.LEVEL_EXCERPT
    assert not {"pictures", "pictures_truncated", "pictures_unchecked"} & external_read.keys()


def test_a_declared_purpose_that_narrows_the_note_lists_no_picture(vault, warm_managed_cell):
    """The note is released in full to this reader unless the read declares `marketing`: the pointers follow the
    purpose the read declared, not the one the reader holds."""
    _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]")
    _withhold_from_external(vault, "Harbour walk.md", ceiling=5)
    rule = vault / "Knowledge Base/_Governance/rules/hidden.yaml"
    rule.write_text(rule.read_text(encoding="utf-8") + "purpose: marketing\npurpose_condition: matches\n", encoding="utf-8")
    _ready_for_pointers(vault, warm_managed_cell)

    undeclared = _read(vault, note, EXTERNAL)
    declared = _read(vault, note, EXTERNAL, purpose="marketing")

    assert undeclared.get("pictures")
    assert declared["release_level"] == egress.LEVEL_EXCERPT
    assert not {"pictures", "pictures_truncated", "pictures_unchecked"} & declared.keys()


def test_a_read_note_past_the_pointer_budget_says_its_pictures_were_cut(vault, warm_managed_cell):
    names = ("20240714_180233.jpg", "20240714_180500.jpg", "20240715_091500.jpg", "20240715_092000.jpg")
    for name in names:
        _photo(vault, name, album="Summer trip", collection_path=f"Day 2/{name}")
    note = _note(vault, "Harbour walk", "Harbour walk.\n\n" + "\n\n".join(f"![[{name}]]" for name in names))
    _ready_for_pointers(vault, warm_managed_cell)

    read = _read(vault, note)

    assert len(read["pictures"]) == 3
    assert read["pictures_truncated"] is True


def test_a_read_that_cannot_resolve_links_says_its_pictures_were_not_checked(vault, warm_managed_cell):
    """No resident link resolver is unknown, which is not the same as a note with no pictures."""
    _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    linking = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]")
    plain = _note(vault, "Quay notes", "Nothing is linked here.")
    warm_managed_cell(vault)  # the cell is served, but no resolver has been built yet

    read = _read(vault, linking)
    nothing_to_check = _read(vault, plain)

    assert "pictures" not in read
    assert "not checked" in read["pictures_unchecked"]
    assert "We walked the harbour." in read["body"]  # the page itself is served whole
    assert "pictures_unchecked" not in nothing_to_check


def test_a_failing_picture_check_leaves_the_read_whole_and_says_so(vault, warm_managed_cell, monkeypatch):
    _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.\n\n![[20240714_180233.jpg]]")
    _ready_for_pointers(vault, warm_managed_cell)

    def catalogue_gone(*_args, **_kwargs):
        raise RuntimeError("catalogue gone")

    monkeypatch.setattr(lexstore, "page_file_types", catalogue_gone)

    read = _read(vault, note)

    assert "pictures" not in read
    assert "not checked" in read["pictures_unchecked"]
    assert "We walked the harbour." in read["body"]


# --- the next action ------------------------------------------------------------------------------


def test_an_agent_shows_a_photo_found_through_its_note():
    note = {
        "path": "Knowledge Base/Harbour walk.md", "type": "insight", "title": "Harbour walk",
        "pictures": [
            {"path": "Photos/a.jpg.md", "media_type": "image", "media_file": "Photos/a.jpg",
             "label": "Summer trip · Day 2"},
        ],
    }

    move = read_next_action.move({"hits": [note]}, search=True)

    assert move is not None and move["state"] == "media_view"
    assert move["args"] == {"media": "image", "path": "Photos/a.jpg"}


# --- re-chunking after the picture terms move ----------------------------------------------------


def test_a_second_worker_start_queues_no_picture_again(vault, warm_managed_cell, monkeypatch):
    """The upgrade queues each picture page once: a worker that queued them again on every start
    would re-chunk every photo on every restart."""
    photo = _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    note = _note(vault, "Harbour walk", "We walked the harbour.")
    warm_managed_cell(vault)
    # A service cell with a working encoder; the cell warm-up above turns embeddings off.
    monkeypatch.setenv("EXOMEM_CLOUD_CELL", "1")
    monkeypatch.setenv("EXOMEM_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EXOMEM_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    model = SimpleNamespace(texts_fit=lambda _texts: True)
    monkeypatch.setattr(embeddings, "_MODEL", model)
    monkeypatch.setattr(embeddings, "get_model", lambda: model)
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, *, is_query=False: np.ones((len(texts), embeddings.VECTOR_DIM), dtype=np.float32),
    )
    readiness.reset()
    assert embeddings.upsert_after_write_status(vault, [vault / photo, vault / note]).status == "completed"
    deferred_index.clear_receipts(vault, deferred_index.snapshot(vault))  # the writes' own debt is settled
    newer = picture_terms.PICTURE_TERMS_VERSION + 1
    monkeypatch.setattr(picture_terms, "PICTURE_TERMS_VERSION", newer)
    index = embeddings.get_embedding_index(vault)
    assert index.stale_picture_terms([photo], newer) == [photo]

    first = semantic_drain.SemanticDrain(vault)
    try:
        first._turn()  # noqa: SLF001 - the worker's first turn, without its thread
        if first._bulk_thread is not None:  # noqa: SLF001
            first._bulk_thread.join(timeout=10)  # noqa: SLF001
    finally:
        first.stop(timeout=5)
    queued_again = semantic_drain.enqueue_stale_pictures(vault)

    assert index.stale_picture_terms([photo], newer) == []
    assert not deferred_index.snapshot(vault, paths={photo})
    assert queued_again == 0
    readiness.reset()


def test_a_drain_outside_the_service_re_chunks_a_queued_picture(vault, warm_managed_cell, monkeypatch):
    """A queued picture whose file did not change is still stale: a drain that judged it by its file
    clock alone retired the upgrade's debt and left the photo without its new terms."""
    photo = _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    warm_managed_cell(vault)
    monkeypatch.delenv("EXOMEM_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    model = SimpleNamespace(texts_fit=lambda _texts: True)
    monkeypatch.setattr(embeddings, "_MODEL", model)
    monkeypatch.setattr(embeddings, "get_model", lambda: model)
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, *, is_query=False: np.ones((len(texts), embeddings.VECTOR_DIM), dtype=np.float32),
    )
    readiness.reset()
    assert embeddings.upsert_after_write_status(vault, [vault / photo]).status == "completed"
    deferred_index.clear_receipts(vault, deferred_index.snapshot(vault))
    newer = picture_terms.PICTURE_TERMS_VERSION + 1
    monkeypatch.setattr(picture_terms, "PICTURE_TERMS_VERSION", newer)
    index = embeddings.get_embedding_index(vault)
    deferred_index.ensure_receipts(vault, [photo])

    index_sync.drain_deferred_work(vault)

    assert index.stale_picture_terms([photo], newer) == []
    readiness.reset()


def test_a_full_rebuild_leaves_no_picture_to_embed_again(vault, warm_managed_cell, monkeypatch):
    """A rebuild cuts every picture with the current terms: if it did not record that, the next pass
    would embed the whole photo library a second time."""
    photo = _photo(vault, "20240714_180233.jpg", album="Summer trip", collection_path="Day 2/20240714_180233.jpg")
    warm_managed_cell(vault)
    monkeypatch.setenv("EXOMEM_CLOUD_CELL", "1")
    monkeypatch.setenv("EXOMEM_CLOUD_RESOURCE_POLICY", "service-v1")
    monkeypatch.delenv("EXOMEM_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    model = SimpleNamespace(texts_fit=lambda _texts: True)
    monkeypatch.setattr(embeddings, "_MODEL", model)
    monkeypatch.setattr(embeddings, "get_model", lambda: model)
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, *, is_query=False: np.ones((len(texts), embeddings.VECTOR_DIM), dtype=np.float32),
    )
    readiness.reset()
    index = embeddings.get_embedding_index(vault)

    assert index.rebuild_all() > 0

    assert index.stale_picture_terms([photo], picture_terms.PICTURE_TERMS_VERSION) == []
    assert semantic_drain.enqueue_stale_pictures(vault) == 0
    readiness.reset()
