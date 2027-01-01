"""What one saved item is (OpenSpec remove-item-from-cloud-cell, task 3): its pages, its files and its proven copies.

Each test makes a small account of files by hand. `test_cell_remove_modes` proves that a store cell gives the same.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from _cell_remove import account, number, put, put_file, put_in_trash

from evermatter import cell_remove_set
from evermatter.cell_remove_carry import CarryRefused, Code, Folders, Place
from evermatter.cell_remove_set import REMEDY, ItemSet, Kind, PlanRefused, Refusal
from evermatter.state_families import Tree

WORDS = "Nine grey boats lay in the harbour before the evening tide turned to the north."
RECORDING_WORDS = "The keeper reads the numbers of the lamp aloud and writes each of them down twice."


@pytest.fixture
def folders(tmp_path) -> Folders:
    return account(tmp_path)


def kinds(found: ItemSet) -> dict[str, Kind]:
    return {each.place.path: each.kind for each in found.members}


def refused(folders: Folders, item: str, **more) -> dict[Refusal, set[str]]:
    with pytest.raises(PlanRefused) as stopped:
        cell_remove_set.resolve(folders, item, **more)
    assert WORDS not in str(stopped.value) and "Knowledge Base" not in str(stopped.value), "a message holds no text"
    return {code: {place.path for place in places} for code, places in stopped.value.refusals.items()}


def bound(folders: Folders, path: str, body: bytes) -> str:
    """The fields of a page that files an original with its digest, after the original is written."""
    original = put_file(folders, path, body)
    return (f"evidence_file: {original}\nbinary_sha256: {hashlib.sha256(body).hexdigest()}\n"
            f"binary_size: {len(body)}\n")


# ------------------------------------------------------------------------------------------------- the pages of an item


def test_a_long_text_goes_with_its_parts_and_its_original(folders):
    """Defect: the further parts of a long text stay, so the account keeps most of the text."""
    item = put(folders, "Sources/Tide Book.md", 1, bound(folders, "Sources/tide-book.pdf", b"%PDF tide book"), WORDS)
    part = put(folders, "Sources/.Tide Book.parts/part-02.md", 2, 'part_of: "[[Knowledge Base/Sources/Tide Book]]"\n', WORDS)
    put(folders, "Sources/Other Book.md", 3, "", "Another text.")

    found = cell_remove_set.resolve(folders, item)

    assert kinds(found) == {item: Kind.ITEM, part: Kind.PART, "Knowledge Base/Sources/tide-book.pdf": Kind.ORIGINAL}
    assert found.identities == {number(1), number(2)} and found.page == item and found.title == "Tide Book"


def test_a_video_goes_with_its_frames_and_their_pictures(folders):
    """Defect: a frame that was cut from the video stays as a page and a picture of its own."""
    item = put(folders, "Sources/Harbour Film.md", 1, bound(folders, "Sources/harbour.mp4", b"film"), WORDS)
    frame = put(folders, "Sources/Harbour Film frame 1.md", 2, bound(folders, "Sources/frame-1.png", b"picture")
                + 'parent_media: "[[Knowledge Base/Sources/Harbour Film]]"\n')
    found = cell_remove_set.resolve(folders, number(1))
    assert kinds(found) == {item: Kind.ITEM, "Knowledge Base/Sources/harbour.mp4": Kind.ORIGINAL, frame: Kind.PART,
                            "Knowledge Base/Sources/frame-1.png": Kind.ORIGINAL}


def test_a_container_goes_with_its_members(folders):
    """Defect: the members of a signed container stay, or a nested link key of the registry is not read."""
    item = put(folders, "Sources/Signed Papers.md", 1, bound(folders, "Sources/papers.asice", b"container"))
    member = put(folders, "Sources/Signed Paper One.md", 2,
                 f'container_member:\n  parent_page: "[[Knowledge Base/Sources/Signed Papers]]"\n  name: one.pdf\n'
                 f'{bound(folders, "Sources/one.pdf", b"paper one")}', WORDS)
    assert kinds(cell_remove_set.resolve(folders, item))[member] is Kind.PART


def test_a_recording_stays_without_the_words_that_it_copied(folders):
    """Defect: a removed transcript lives on in the page of its recording, or the recording goes with its transcript."""
    transcript = put(folders, "Sources/Lamp Transcript.md", 1, "", RECORDING_WORDS)
    recording = put(folders, "Sources/Lamp Recording.md", 2,
                    bound(folders, "Sources/lamp.m4a", b"sound") + 'text_from: "[[Knowledge Base/Sources/Lamp Transcript]]"\n',
                    f"My own line about the lamp.\n\n## Extracted text\n\n{RECORDING_WORDS}")

    found = cell_remove_set.resolve(folders, transcript)

    assert recording not in found.paths() and set(found.cleared) == {recording}
    left = found.cleared[recording].decode()
    assert RECORDING_WORDS not in left and "text_from" not in left and "My own line about the lamp." in left


def test_comments_go_only_with_their_last_owner(folders):
    """Defect: a page of comments that another filing of the same video still needs goes, or the last one stays."""
    comments = put(folders, "Sources/Film Comments.md", 3, "", WORDS)
    named = 'discussion: "[[Knowledge Base/Sources/Film Comments]]"\n'
    first = put(folders, "Sources/Film One.md", 1, named)
    second = put(folders, "Sources/Film Two.md", 2, named)

    found = cell_remove_set.resolve(folders, first)
    assert comments not in found.paths() and dict(found.shared) == {comments: (second,)}

    (folders.vault / second).unlink()
    assert kinds(cell_remove_set.resolve(folders, first)) == {first: Kind.ITEM, comments: Kind.COMMENTS}


def test_an_original_that_another_filing_names_stays(folders):
    """Defect: the removal of one filing takes the file of the other one."""
    fields = bound(folders, "Sources/chart.png", b"chart")
    item, other = put(folders, "Sources/Chart One.md", 1, fields), put(folders, "Sources/Chart Two.md", 2, fields)
    found = cell_remove_set.resolve(folders, item)
    assert kinds(found) == {item: Kind.ITEM}
    assert dict(found.shared) == {"Knowledge Base/Sources/chart.png": (other,)}


def test_the_digest_follows_the_item_and_nothing_else(folders):
    """Defect: an edit of another page asks the owner every question again, or an edit of the item asks none."""
    item = put(folders, "Notes/Tide Plan.md", 1, "", WORDS)
    before = cell_remove_set.resolve(folders, item).digest
    put(folders, "Notes/Another.md", 2, "", "Another note.")
    assert cell_remove_set.resolve(folders, item).digest == before
    put(folders, "Notes/Tide Plan.md", 1, "", f"{WORDS} And east.")
    assert cell_remove_set.resolve(folders, item).digest != before


# ------------------------------------------------------------------------------------------------------- copies in Trash


def test_the_copy_in_trash_goes_also_when_the_item_moved_after_the_deletion(folders):
    """Defect: a copy is matched by today's path alone, so a moved item leaves it behind."""
    old = "Knowledge Base/Notes/Old Plan.md"
    item = put(folders, "Notes/New Plan.md", 1, f"moved_from:\n  - path: {old}\n", WORDS)
    copy = put_in_trash(folders, "Old Plan.md", old, 1, text=WORDS)
    found = cell_remove_set.resolve(folders, item)
    assert kinds(found) == {item: Kind.ITEM, copy: Kind.TRASH_COPY, f"{copy}.meta.json": Kind.TRASH_COPY}


@pytest.mark.parametrize("where", ["live", "trash"])
@pytest.mark.parametrize("whose", ["item", "part"])
def test_two_pages_with_one_reference_end_the_plan(folders, where, whose):
    """Defect: a page that only shares the reference is removed with the item, or stays and takes over its citations."""
    item = put(folders, "Sources/Tide Book.md", 1, "", WORDS)
    part = put(folders, "Sources/.Tide Book.parts/part-02.md", 2, 'part_of: "[[Knowledge Base/Sources/Tide Book]]"\n')
    shared, ours = (1, item) if whose == "item" else (2, part)
    other = (put(folders, "Notes/Stranger.md", shared, "", "Its own text.") if where == "live" else
             put_in_trash(folders, "Stranger.md", "Knowledge Base/Notes/Stranger.md", shared, text="Its own text."))
    before = {file: file.read_bytes() for file in folders.vault.rglob("*") if file.is_file()}

    # The reference alone names both pages, so the item is named by its path here.
    assert refused(folders, item) == {Refusal.SHARED_REFERENCE: {ours, other}}
    assert {file: file.read_bytes() for file in folders.vault.rglob("*") if file.is_file()} == before


def test_a_file_with_the_same_bytes_is_no_copy_of_the_item(folders):
    """Defect: a match by digest alone takes a file that somebody saved for another reason."""
    item = put(folders, "Sources/Chart.md", 1, bound(folders, "Sources/chart.png", b"chart"))
    same = put_file(folders, "Notes/wallpaper.png", b"chart")
    lost = put_file(folders, "_trash/2026-01-05/wallpaper.png", b"chart")
    (folders.vault / f"{lost}.meta.json").write_text(json.dumps({"original_path": "Knowledge Base/Notes/old.png"}))
    assert not {same, lost} & cell_remove_set.resolve(folders, item).paths()


# ------------------------------------------------------------------------------------------------------------- refusals


def test_a_part_a_frame_and_a_member_name_the_page_that_they_belong_to(folders):
    """Defect: one page of several is removed alone, or the refusal does not say which page to name."""
    item = put(folders, "Sources/Tide Book.md", 1)
    link = '"[[Knowledge Base/Sources/Tide Book]]"'
    parts = [put(folders, "Sources/.Tide Book.parts/part-02.md", 2, f"part_of: {link}\n"),
             put(folders, "Sources/Frame.md", 3, f"parent_media: {link}\n"),
             put(folders, "Sources/Member.md", 4, f"container_member:\n  parent_page: {link}\n")]
    for part in parts:
        assert refused(folders, part) == {Refusal.BELONGS_TO_PAGE: {part, item}}


@pytest.mark.parametrize("path", ["index.md", "log.md", "_Schema/SKILL.md", "Entities/People/Somebody.md"])
def test_pages_of_the_service_and_entities_are_protected(folders, path):
    """Defect: a run removes a page that the service needs, or the page of an Entity with its history."""
    kind = "type: entity\nentity_type: person\n" if path.startswith("Entities/") else "type: note\n"
    page = put_file(folders, path, f"---\ntitle: Kept\n{kind}exomem_id: {number(1)}\n---\n\nText.\n")
    assert refused(folders, page) == {Refusal.PROTECTED: {page}}


def test_an_item_that_is_missing_deleted_or_without_a_reference_says_what_to_do(folders):
    """Defect: an empty plan for a mistyped reference reads like a finished removal."""
    assert refused(folders, number(9)) == {Refusal.NOT_FOUND: set()}
    gone = put_in_trash(folders, "Gone.md", "Knowledge Base/Notes/Gone.md", 2)
    assert refused(folders, number(2)) == {Refusal.ONLY_IN_TRASH: {gone}}
    bare = put(folders, "Notes/Bare.md", None)
    assert refused(folders, bare) == {Refusal.NO_REFERENCE: {bare}}
    assert set(REMEDY) == set(Refusal) and all(REMEDY.values())


def test_the_request_note_must_exist_and_stay(folders):
    """Defect: the run removes the page that holds the request and the answers."""
    item = put(folders, "Notes/Tide Plan.md", 1)
    request = put(folders, "Notes/Request.md", 2)
    assert refused(folders, item, note=number(7)) == {Refusal.NOTE_NOT_FOUND: set()}
    assert refused(folders, item, note=item) == {Refusal.NOTE_IN_SET: {item}}
    assert cell_remove_set.resolve(folders, item, note=request).paths() == {item}


def test_a_link_that_can_mean_two_pages_is_never_decided_here(folders):
    """Defect: a page goes because of a short link that means another page."""
    item = put(folders, "Sources/North/Tide Book.md", 1)
    other = put(folders, "Sources/South/Tide Book.md", 2)
    page = put(folders, "Sources/Page Two.md", 3, 'part_of: "[[Tide Book]]"\n')
    assert refused(folders, item) == {Refusal.LINK_UNSURE: {page, item, other}}


def test_a_page_that_cannot_be_read_is_named(folders):
    """Defect: a page with a broken header is passed over, although it may belong to the item."""
    item = put(folders, "Notes/Tide Plan.md", 1)
    broken = put_file(folders, "Notes/Broken.md", b"\xff\xfe not text")
    assert cell_remove_set.resolve(folders, item).unread == (Place(Tree.VAULT, broken),)


def test_a_damaged_store_refuses_and_names_the_file(folders):
    """Defect: a store that cannot be opened counts as an account without one, so its pages are missing."""
    item = put(folders, "Notes/Tide Plan.md", 1)
    Path(folders.state / "collections.sqlite").write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    with pytest.raises(CarryRefused) as stopped:
        cell_remove_set.resolve(folders, item)
    assert {code: [place.path for place in places] for code, places in stopped.value.blockers.items()} == {
        Code.UNREADABLE: ["collections.sqlite"]}
