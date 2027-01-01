"""The discussion file that `evermatter save --file` builds from a metadata file's comments.

Every comment, name and address here is invented.
"""

from __future__ import annotations

import datetime as dt
import json

from exomem import link_discussion

NOW = dt.datetime(2026, 12, 1, 9, 30, tzinfo=dt.timezone.utc)
POST = {"provider": "ExampleProvider", "provider_id": "743933", "page_url": "https://example.test/posts/743933"}


def _reduce(metadata: dict, *, max_comments: int = 500) -> link_discussion.Discussion:
    return link_discussion.reduce(metadata, max_comments=max_comments, now=NOW, **POST)


def test_a_comment_keeps_no_author_id_no_address_and_no_estimated_date() -> None:
    """A private or address-bearing field that leaves the device in the discussion file, or an estimate kept as a date."""
    comment = {
        "id": "c1", "parent": "root", "text": "A kept comment.", "author": "A Reader",
        "author_id": "AUTHOR-ID-1234", "author_thumbnail": "https://img.example.test/avatar/1?sig=SECRET",
        "author_url": "https://example.test/profile/AUTHOR-ID-1234", "like_count": 3,
        "_time_text": "3 months ago", "timestamp": 1_700_000_000,
        "author_is_uploader": False, "is_pinned": True, "is_favorited": False,
    }

    reduced = _reduce({"comments": [comment]})

    assert reduced.document["comments"] == [{
        "id": "c1", "parent": "root", "author": "A Reader", "text": "A kept comment.",
        "author_is_uploader": False, "is_pinned": True, "is_favorited": False,
        "like_count": 3, "time_text": "3 months ago",
    }]
    for left_out in ("AUTHOR-ID-1234", "avatar", "SECRET", "profile", "2023"):
        assert left_out not in reduced.to_bytes().decode()


def test_a_comment_with_a_relative_text_keeps_no_date_and_one_without_keeps_its_timestamp_date() -> None:
    """An invented date for a comment that only said "3 months ago", or a comment that loses the time its provider states."""
    comments = [
        {"id": "relative", "text": "a", "_time_text": "3 months ago", "timestamp": 1_700_000_000},
        {"id": "stated", "text": "b", "timestamp": 1_700_000_000},
        {"id": "none", "text": "c"},
    ]

    kept = {c["id"]: c for c in _reduce({"comments": comments}).document["comments"]}

    assert "date" not in kept["relative"] and kept["relative"]["time_text"] == "3 months ago"
    assert kept["stated"]["date"] == "2023-11-14" and "time_text" not in kept["stated"]
    assert "date" not in kept["none"] and "time_text" not in kept["none"]


def test_the_file_records_the_stated_count_beside_the_kept_count_and_the_keys_no_comment_held() -> None:
    """A renamed upstream key that loses data without a trace, or an unknown count that reads as zero."""
    comments = [{"id": "c1", "text": "A kept comment.", "author": "A Reader", "_time_text": "1 day ago"}]
    stated = _reduce({"comment_count": 40, "epoch": 1_764_000_000, "comments": comments}).document
    unstated = _reduce({"comments": comments}).document

    assert (stated["comment_count"], stated["comments_in_metadata"], stated["comments_kept"]) == (40, 1, 1)
    assert (stated["captured"], stated["captured_from"]) == ("2025-11-24T16:00:00Z", "metadata")
    assert unstated["comment_count"] == "unknown"
    assert (unstated["captured"], unstated["captured_from"]) == ("2026-12-01T09:30:00Z", "command")
    # Upstream renaming `like_count` shows here, and not as a silent loss.
    assert "like_count" in stated["absent_keys"] and "author" not in stated["absent_keys"]


def test_more_comments_than_the_maximum_keep_the_first_ones_in_order_and_state_the_counts() -> None:
    """An unbounded file, a reordered thread, or a cut that the file does not mention."""
    comments = [{"id": f"c{n}", "text": f"comment {n}", "parent": "root" if n % 3 == 0 else f"c{n - n % 3}"} for n in range(1200)]

    reduced = _reduce({"comment_count": 1500, "comments": comments}, max_comments=500)
    document = json.loads(reduced.to_bytes())

    assert [c["id"] for c in document["comments"]] == [f"c{n}" for n in range(500)]
    assert (document["comment_count"], document["comments_in_metadata"], document["comments_kept"]) == (1500, 1200, 500)
    assert (reduced.kept, reduced.held, reduced.stated) == (500, 1200, 1500)


def test_long_comments_stop_at_the_bytes_a_query_reads_and_say_so() -> None:
    """A file kept but too large for dataset.query to read, or a byte cut that the counts do not show."""
    comments = [{"id": f"c{n}", "text": "x" * 400} for n in range(100)]
    bound = 8_000

    reduced = link_discussion.reduce(
        {"comment_count": 100, "comments": comments}, max_comments=10_000, now=NOW, max_bytes=bound, **POST
    )
    document = json.loads(reduced.to_bytes())

    assert len(reduced.to_bytes()) <= bound
    assert reduced.bounded and 0 < reduced.kept < 100
    assert [c["id"] for c in document["comments"]] == [f"c{n}" for n in range(reduced.kept)]
    assert document["comments_kept"] == reduced.kept and document["stopped_by_size"] is True


def test_a_thread_keeps_its_first_replies_and_the_file_states_both_limits() -> None:
    """A thread of hundreds of replies that fills the file, or a cut that the file does not say it made."""
    comments = [{"id": "top1", "text": "first", "parent": "root"}]
    comments += [{"id": f"r{n}", "text": f"reply {n}", "parent": "top1"} for n in range(8)]
    comments += [{"id": "top2", "text": "second", "parent": "root"}, {"id": "r-late", "text": "late", "parent": "top2"}]

    reduced = link_discussion.reduce(
        {"comment_count": 40, "comments": comments}, max_comments=500, max_replies=3, now=NOW, **POST
    )
    document = json.loads(reduced.to_bytes())

    assert [c["id"] for c in document["comments"]] == ["top1", "r0", "r1", "r2", "top2", "r-late"]
    assert (document["max_comments"], document["max_replies_per_thread"]) == (500, 3)
    assert document["all_comments"] is False
    assert (document["comments_in_metadata"], document["comments_kept"]) == (11, 6)


def test_a_file_without_a_reply_limit_states_no_limit() -> None:
    """`evermatter save --file` output that changes shape because the media-text route needs a limit."""
    document = _reduce({"comments": [{"id": "c1", "text": "one"}]}).document

    assert not {"max_comments", "max_replies_per_thread", "all_comments"} & set(document)


def _threads(threads: int, replies: int, **limits) -> link_discussion.Numbers:
    """The numbers of a file with so many top-level comments, each with so many replies."""
    comments = [
        {"id": f"c{n}-{m}", "text": "words", "parent": "root" if m == 0 else f"c{n}-0"}
        for n in range(threads) for m in range(replies + 1)]
    return link_discussion.reduce(
        {"comment_count": 90, "comments": comments, "epoch": NOW.timestamp()}, max_comments=10_000, now=NOW, **limits, **POST
    ).numbers


def test_the_file_of_a_read_of_all_comments_says_so_with_its_numbers_and_its_time() -> None:
    numbers = _threads(4, 1, max_replies=5, all_comments=True)

    assert (numbers.kept, numbers.top_level, numbers.stated, numbers.read_at) == (8, 4, 90, NOW)
    assert numbers.all_comments and numbers.replies_limited


def test_a_file_without_numbers_of_its_own_gives_none_and_is_compared_with_nothing() -> None:
    """An owner can point a Source at any file, and a damaged number must not keep a new read away."""
    for document in (None, [], {}, {"comments_kept": "many", "comment_count": -1, "captured": "yesterday", "comments": "none"}):
        numbers = link_discussion.numbers_in(document)
        assert (numbers.kept, numbers.stated, numbers.read_at, numbers.all_comments) == (None, None, None, False)
        assert not numbers.far_more_than(_threads(1, 0, max_replies=5))


def test_a_read_is_poor_below_half_of_the_saved_comments() -> None:
    saved = _threads(10, 0, max_replies=5)

    assert saved.far_more_than(_threads(4, 0, max_replies=5))
    assert not saved.far_more_than(_threads(5, 0, max_replies=5))


def test_a_saved_file_with_every_reply_is_compared_by_its_top_level_comments() -> None:
    """A whole discussion from a person's own download holds replies that the service never keeps, so each new read looked poor."""
    whole = _threads(10, 20)

    assert whole.kept == 210 and not whole.replies_limited
    assert not whole.far_more_than(_threads(9, 5, max_replies=5))
    assert whole.far_more_than(_threads(4, 5, max_replies=5))
