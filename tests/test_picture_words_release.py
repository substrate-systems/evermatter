"""The order of a picture search tells its reader nothing about a page that release withholds.

Release withholds a page after the search ranked it. A withheld picture must therefore neither count as one that
holds the words nor take a turn, and a withheld frame must not make its video lead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_find_release_borrowed import (
    EXTERNAL,
    RULE_ID,
    SCOPE_ID,
    STORE_MODES,
    _drop_caches,
    _hits,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_picture_words import _page
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter.governance.principal import RequestPrincipal, owner_principal

OPEN = "Knowledge Base/Notes/Browse/Harbour"
CLOSED = f"{OPEN}/Closed"
READERS = pytest.mark.parametrize("who", [EXTERNAL, owner_principal()], ids=["external", "owner"])


@pytest.fixture(autouse=True)
def switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_SEARCH_PICTURE_WORDS", "on")


def _write(root: Path, pages: list[tuple[str, dict]], withheld: str, who: RequestPrincipal) -> None:
    """Write pictures that the word lanes rank in the order given, and withhold `withheld` from `who`.

    Every page has the same length. The earlier it stands, the oftener it holds the word and the later its date.
    """
    for place, (media, picture) in enumerate(pages):
        words = " ".join(["quillwort"] * (len(pages) - place) + ["harbour"] * place)
        field = "text" if picture.pop("holds", False) else "caption"
        page = root / f"{media}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(
            _page(media, {"text": "nothing", "caption": "nothing"} | picture | {field: words},
                  updated=f"2026-03-{20 - place}", **picture.pop("fields", {})),
            encoding="utf-8",
        )
    governance = root / "Knowledge Base" / "_Governance"
    for name, text in {
        "scopes": f"name: Closed\nid: {SCOPE_ID}\npaths: {json.dumps([withheld])}\n",
        "rules": f'id: {RULE_ID}\nscope_ids: ["{SCOPE_ID}"]\naudience: {who.audience_id}\nceiling: 0\n',
    }.items():
        (governance / name).mkdir(parents=True, exist_ok=True)
        (governance / name / "closed.yaml").write_text(f"governance_version: 1\n{text}", encoding="utf-8")


def _found(root: Path, store: bool, who: RequestPrincipal, **options: object) -> list[str]:
    build_indexes(root)
    if store:
        assert migrate_apply(root) == 0
    _drop_caches()
    hits = _hits(root, who, query="quillwort", mode="hybrid", **options)
    return [Path(hit["path"]).name.split(".")[0] for hit in hits]


@STORE_MODES
@READERS
def test_a_withheld_picture_with_the_word_takes_no_turn(vault, store, who) -> None:  # noqa: F811
    _write(vault, [
        (f"{OPEN}/photo-1.jpg", {}),
        (f"{CLOSED}/secret.jpg", {"holds": True}),
        (f"{OPEN}/photo-2.jpg", {}),
        (f"{OPEN}/sign.jpg", {"holds": True}),
        (f"{OPEN}/photo-3.jpg", {}),
    ], "Notes/Browse/Harbour/Closed/**", who)

    # With a turn for the withheld picture, photo-1 would stand first.
    assert _found(vault, store, who, file_types=["image"]) == ["sign", "photo-1", "photo-2", "photo-3"]


@STORE_MODES
@READERS
def test_a_withheld_photo_without_the_word_takes_no_turn(vault, store, who) -> None:  # noqa: F811
    _write(vault, [
        (f"{CLOSED}/secret.jpg", {}),
        (f"{OPEN}/photo-1.jpg", {}),
        (f"{OPEN}/photo-2.jpg", {}),
        (f"{OPEN}/sign-1.jpg", {"holds": True}),
        (f"{OPEN}/sign-2.jpg", {"holds": True}),
    ], "Notes/Browse/Harbour/Closed/**", who)

    # With a turn for the withheld photo, sign-2 would follow sign-1.
    assert _found(vault, store, who, file_types=["image"]) == ["sign-1", "photo-1", "sign-2", "photo-2"]


@STORE_MODES
@READERS
def test_a_withheld_frame_does_not_make_its_video_lead(vault, store, who) -> None:  # noqa: F811
    tour = f"{OPEN}/tour.mp4"
    _write(vault, [
        (f"{OPEN}/walk.mp4", {"kind": "video"}),
        (tour, {"kind": "video"}),
        (f"{tour}.frames/scene-000-001.jpg", {"holds": True, "fields": {"parent_media": tour, "frame_ts": 1.0}}),
    ], "Notes/Browse/Harbour/tour.mp4.frames/**", who)

    assert _found(vault, store, who, file_types=["video"]) == ["walk", "tour"]
