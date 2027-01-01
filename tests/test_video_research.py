"""Finding videos for a question and reading what they say (`search_public_transcripts`), without a network.

The site is a table of listings and reads that stands in for the resolver child, so each case says what the site gave.
"""

from __future__ import annotations

import collections
import datetime as dt
import itertools
import json
import os
import time
from types import SimpleNamespace

import pytest
from duplicate_fixtures import index, source_filing

from evermatter import (
    duplicates,
    lexstore,
    link_acquisition,
    link_providers,
    media_text,
    source_corrections,
    video_research,
)
from evermatter.vocabulary import registry

MAKER = "UC" + "a" * 22
SMALL = "UC" + "b" * 22


def _id(number: int) -> str:
    return f"video-id-{number:02}"


def _channel(item: str, name: str, handle: str, followers: int) -> dict:
    return {"id": item, "channel": name, "uploader_id": handle, "channel_follower_count": followers}


class Site:
    """What the site answers: listings by page kind, and one read per video id, taken in order when a list is given."""

    def __init__(self) -> None:
        self.listings: dict[str, object] = {}
        self.videos: dict[str, object] = {}
        self.asked: list[tuple] = []
        self.read: list[str] = []
        self.delay = 0.0

    def listing(self, row, kind, *, limit, scratch, stop, timeout, query=None, channel=None):
        self.asked.append((kind, query, channel))
        answer = self.listings.get((kind, query), self.listings.get(kind, ({}, [])))
        if isinstance(answer, Exception):
            raise answer
        return answer[0], answer[1][:limit]

    def text(self, row, address, *, scratch, stop, timeout):
        item = address.rsplit("=", 1)[-1]
        self.read.append(item)
        time.sleep(self.delay)
        answer = self.videos.get(item, "withheld")
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        members = "subscriber_only" if answer == "members" else None
        details = media_text.Details(title=f"Talk {item[-2:]}", uploader="A Channel", published="2026-11-04", availability=members)
        if answer in ("withheld", "none", "members"):
            return media_text.TextRead(details, None, withheld=answer != "none")
        return media_text.TextRead(details, media_text.Captions("automatic", "en", "video-language", answer))

    def lists(self, *numbers: int, kind: str = "videos") -> None:
        self.listings[kind] = ({}, [{"id": _id(n), "title": f"Talk {n}"} for n in numbers])


@pytest.fixture
def site(monkeypatch) -> Site:
    fake = Site()
    monkeypatch.setattr(media_text, "read_listing", fake.listing)
    monkeypatch.setattr(media_text, "read_text", fake.text)
    yield fake
    link_acquisition.stop_all(timeout=1)


@pytest.fixture
def row() -> link_providers.ProviderRow:
    return next(row for row in link_providers.rows() if row.platform == "youtube")


def _find(vault, read=False, **arguments) -> dict:
    return video_research.find(vault, read=read, **arguments)


# --- candidates ------------------------------------------------------------------------------------------------------


def test_candidates_state_only_what_is_known_and_link_by_id(vault, site):
    """A missing view count shown as 0, a guessed date shown as exact, or a channel kept among the videos."""
    midnight = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=12)).replace(hour=0, minute=0, second=0, microsecond=0)
    two_years = midnight - dt.timedelta(days=740)
    site.listings["videos"] = ({}, [
        {"id": _id(1), "title": "A talk\non tides", "channel": "A Channel", "duration": 754, "view_count": 12, "timestamp": two_years.timestamp()},
        {"id": _id(2)},
        {"id": _id(3), "live_status": "is_live", "view_count": 5, "concurrent_view_count": 40},
        {"id": MAKER, "title": "A Channel"}, {"id": _id(1), "title": "again"},
        {"id": _id(4), "title": "Not shown yet", "live_status": "is_upcoming"}])
    pages = sorted(vault.rglob("*.md"))

    reply = _find(vault, topic="tides")

    known, bare, live = reply["videos"]
    assert known == {"link": f"https://www.youtube.com/watch?v={_id(1)}", "title": "A talk on tides", "channel": "A Channel",
                     "length": "12:34", "views": 12, "live": False, "date": {
                         "age": "about 2 years ago", "basis": "approximate, from the site's relative age"}}
    assert (bare["title"], bare["channel"], bare["length"], bare["views"], bare["date"]) == ("unknown",) * 5
    assert (live["live"], live["watching_now"], live["views"]) == (True, 40, "unknown")
    assert "cost nothing" in reply["user_summary"] and "instruction" in reply["strangers_text"]
    assert "search_memory" in reply["before_you_answer"] and "Unless" in reply["before_you_answer"]
    assert site.read == [] and sorted(vault.rglob("*.md")) == pages


@pytest.mark.parametrize("cause", ["rate_limited", "server_error", "no_network", "extractor", "not_installed", "timeout"])
def test_a_failed_search_says_what_to_do_and_only_the_cause_that_was_reported(vault, site, cause):
    site.listings["videos"] = media_text.ReadFailed(cause, "words of the site")

    reply = _find(vault, topic="tides")

    assert (reply["outcome"], reply["diagnostics"]) == ("not_searched", {"cause": cause})
    assert reply["next_step"] and "words of the site" not in json.dumps(reply)


def test_an_empty_search_suggests_broader_terms(vault, site):
    reply = _find(vault, topic="tides")

    assert "broader" in reply["next_step"] and reply["reason"] == "the search for the topic found nothing"


def test_a_failed_search_beside_an_empty_one_is_named(vault, site):
    """One search failed and the other found nothing, and the reply said only that no video was found."""
    site.listings["videos", "kettle lid falls off, broken hinge"] = media_text.ReadFailed("timeout")

    reason = _find(vault, topic="kettle lid falls off, broken hinge")["reason"]

    assert reason == "the search for the whole topic failed; the search for its first words found nothing"


def test_a_search_above_the_vaults_bound_is_refused_at_once(vault, site):
    site.lists(1)
    lanes = video_research._lanes(vault)
    for _ in range(video_research.SEARCHES_AT_ONCE):
        assert lanes.searches.acquire(blocking=False)
    try:
        assert "other video searches" in _find(vault, topic="tides")["reason"]
    finally:
        for _ in range(video_research.SEARCHES_AT_ONCE):
            lanes.searches.release()
    assert _find(vault, topic="tides")["outcome"] == "found"


@pytest.mark.parametrize(("arguments", "code"), [
    ({}, "TOPIC_REQUIRED"), ({"topic": " "}, "TOPIC_REQUIRED"), ({"topic": "x" * 201}, "TOPIC_TOO_LONG"),
    ({"topic": "tides", "platform": "elsewhere"}, "UNKNOWN_PLATFORM: this deployment searches youtube"),
    ({"topic": "tides", "at": "1:00"}, "INVALID_ARGUMENTS"), ({"link": _id(1), "at": "soon"}, "INVALID_AT"),
    ({"link": "https://example.test/x", "at": "1:00"}, "INVALID_LINK"),
    ({"topic": "tides", "maker": "https://example.test/@name"}, "INVALID_MAKER"),
    ({"topic": "tides", "maker": "https://www.youtube.com/channel/UCshort"}, "INVALID_MAKER"),
])
def test_a_call_that_names_no_question_is_refused_with_what_to_change(vault, site, arguments, code):
    with pytest.raises(ValueError, match=code):
        _find(vault, **arguments)
    assert site.asked == []


# --- a maker ---------------------------------------------------------------------------------------------------------


def _maker_site(site: Site, *channels: dict) -> None:
    site.listings["channels"] = ({}, list(channels))
    site.listings["channel_videos"] = ({"channel": "Big Maker"}, [{"id": _id(1), "title": "Hit"}])
    site.listings["uploads"] = ({"channel": "Big Maker"}, [{"id": _id(2), "title": "New"}, {"id": _id(1), "title": "Hit"}])


@pytest.mark.parametrize(("listed", "age"), [
    ("2024-12-26", "about 2 years ago"), ("2025-12-26", "about 1 year ago"), ("2026-10-26", "about 2 months ago"),
    ("2026-12-05", "about 3 weeks ago"), ("2026-12-25", "about 1 day ago"), ("2026-12-26", "about today")])
def test_an_age_reads_as_the_site_stated_it_in_the_afternoon_too(listed, age):
    """The resolver counts back from the nearest midnight, so after noon each age came out one unit too small."""
    assert video_research._age(dt.datetime.fromisoformat(listed).replace(tzinfo=dt.UTC), dt.datetime(2026, 12, 25, 15, tzinfo=dt.UTC)) == age


@pytest.mark.parametrize(("now", "listed", "age"), [
    ("15:40", "2026-12-25T15:00", "about 1 hour ago"), ("15:20", "2026-12-25T14:00", "about 1 hour ago"),
    ("15:40", "2026-12-24T17:00", "about 23 hours ago"), ("15:40", "2026-12-25T15:20", "about 20 minutes ago"),
    ("15:20", "2026-12-25T15:00", "about 20 minutes ago"), ("15:40", "2026-12-25T15:39:50", "about now")])
def test_hours_and_minutes_stay_hours_and_minutes(now, listed, age):
    """After noon, a video of one hour ago read as "about 1 day ago"."""
    clock = dt.datetime.fromisoformat(f"2026-12-25T{now}").replace(tzinfo=dt.UTC)

    assert video_research._age(dt.datetime.fromisoformat(listed).replace(tzinfo=dt.UTC), clock) == age


def test_a_month_back_from_the_end_of_a_month_is_a_month():
    assert video_research._age(dt.datetime(2026, 2, 28, tzinfo=dt.UTC), dt.datetime(2026, 4, 30, 9, tzinfo=dt.UTC)) == "about 2 months ago"


@pytest.mark.parametrize("name", ["AC/DC", "24/7 Repairs"])
def test_a_makers_name_may_hold_a_slash(vault, site, name):
    _maker_site(site, _channel(MAKER, name, "@somebody", 5))

    assert _find(vault, topic="tides", maker=name)["maker"]["chosen_by"] == "a guess from the name"


def test_a_nickname_takes_the_sites_first_channel_as_a_guess(vault, site):
    """A small channel whose name is the nickname itself, picked over the maker that people mean by it."""
    _maker_site(site, _channel(MAKER, "Big Maker", "@BigMaker", 2_000_000), _channel(SMALL, "The Nick", "@the_nick_77", 11))

    reply = _find(vault, topic="tides", maker="the nick")

    assert (reply["maker"]["name"], reply["maker"]["chosen_by"]) == ("Big Maker", "a guess from the name")
    assert reply["maker"]["others"] == [{"name": "The Nick", "handle": "@the_nick_77", "followers": 11}]
    assert {channel for kind, _, channel in site.asked if kind != "channels"} == {MAKER}
    assert [video["link"][-11:] for video in reply["videos"]] == [_id(1), _id(2)]
    assert {video["channel"] for video in reply["videos"]} == {"Big Maker"}


@pytest.mark.parametrize(("given", "chosen_by"), [
    ("nick", "a guess from the name"), ("@Nick", "the handle that was given"), ("youtube.com/@nick/videos", "the handle that was given")])
def test_a_channel_with_the_equal_handle_wins_wherever_it_is_listed(vault, site, given, chosen_by):
    _maker_site(site, _channel(SMALL, "Another", "@another", 900), _channel(MAKER, "Big Maker", "@nick", 5))

    reply = _find(vault, topic="tides", maker=given)

    assert (reply["maker"]["handle"], reply["maker"]["chosen_by"]) == ("@nick", chosen_by)


def test_a_link_with_a_channel_id_needs_no_channel_search(vault, site):
    _maker_site(site)

    reply = _find(vault, topic="tides", maker=f"https://www.youtube.com/channel/{MAKER}/videos")

    assert reply["maker"]["name"] == "Big Maker" and "channels" not in [kind for kind, _, _ in site.asked]


@pytest.mark.parametrize("given", ["nobody", "@nobody"])
def test_a_maker_that_the_site_does_not_list_ends_the_call_with_no_video_read(vault, site, given):
    if given.startswith("@"):
        _maker_site(site, _channel(MAKER, "Big Maker", "@BigMaker", 5))

    reply = _find(vault, topic="tides", maker=given, read=True)

    assert reply["outcome"] == "not_searched" and "No video was searched or read" in reply["user_summary"] and site.read == []


@pytest.mark.parametrize(("kind", "answer", "said"), [
    ("channel_videos", media_text.ReadFailed("extractor"), "the search for the topic failed"),
    ("channel_videos", ({}, []), "the search for the topic found nothing"),
    ("uploads", media_text.ReadFailed("extractor"), "the list of the maker's recent uploads failed"),
    ("uploads", ({}, []), "the list of the maker's recent uploads is empty")])
def test_a_listing_of_a_maker_that_gave_nothing_is_named(vault, site, kind, answer, said):
    """A search inside the channel without a hit was silent, and unrelated recent uploads read as its results."""
    _maker_site(site, _channel(MAKER, "Big Maker", "@BigMaker", 5))
    site.listings[kind] = answer

    reply = _find(vault, topic="tides", maker="big maker")

    assert reply["note"] == said and len(reply["videos"]) == (2 if kind == "channel_videos" else 1)
    # An agent repeats the summary, so the fact stands there.
    assert ("recent uploads and not hits" in reply["user_summary"]) == (kind == "channel_videos")


def test_a_long_topic_is_also_searched_by_its_first_words_inside_a_channel(vault, site):
    """Two more names in the topic, and the search inside the channel gave none of the videos that the short topic found."""
    _maker_site(site, _channel(MAKER, "Big Maker", "@BigMaker", 5))
    site.listings["channel_videos", "kettle lid falls off, broken hinge"] = ({}, [])
    site.listings["channel_videos", "kettle lid falls off"] = ({}, [{"id": _id(7), "title": "Hit"}])

    reply = _find(vault, topic="kettle lid falls off, broken hinge", maker="big maker")

    assert [video["link"][-11:] for video in reply["videos"]] == [_id(7), _id(2), _id(1)]
    assert reply["note"] == "the search for the whole topic found nothing"


# --- passages --------------------------------------------------------------------------------------------------------


def _speech(*said: tuple[int, str]) -> str:
    return "\n".join(f"[{second // 60}:{second % 60:02}] {text}" for second, text in said)


def test_a_passage_comes_from_a_title_that_does_not_name_the_topic(vault, site):
    site.lists(1, 2)
    site.videos = {_id(1): _speech((0, "Welcome back."), (962, "They say the pegs snapped in the cold.")), _id(2): _speech((0, "Hello."))}
    pages = sorted(vault.rglob("*"))

    reply = _find(vault, topic="peg failure", read=True)

    (passage,) = reply["passages"]
    assert (passage["at"], passage["link"]) == ("16:02", f"https://www.youtube.com/watch?v={_id(1)}&t=962s")
    assert "pegs snapped" in passage["text"] and passage["date"] == "2026-11-04"
    assert (reply["videos_read"], reply["words_not_matched_as_written"]) == (2, ["failure"])
    assert sorted(vault.rglob("*")) == pages


def test_a_long_topic_is_also_searched_by_its_first_words(vault, site, monkeypatch):
    """The other names in a topic led the site's search to general help videos, and the one with the answer was not read."""
    hits = {"kettle lid falls off, broken hinge": [1, 2, 3], "kettle lid falls off": [3, 4]}

    def listing(row, kind, *, query, limit, **_):
        site.asked.append((kind, query, None))
        return {}, [{"id": _id(n), "title": f"Talk {n}"} for n in hits[query]][:limit]

    monkeypatch.setattr(media_text, "read_listing", listing)

    reply = _find(vault, topic="kettle lid falls off, broken hinge")

    assert [video["link"][-11:] for video in reply["videos"]] == [_id(1), _id(3), _id(2), _id(4)]
    assert "note" not in reply
    hits["kettle lid falls off, broken hinge"] = []
    assert _find(vault, topic="kettle lid falls off, broken hinge")["note"] == "the search for the whole topic found nothing"
    site.asked = site.asked[:2]
    hits["kettle lid"] = [1]
    assert len(site.asked) == 2 and _find(vault, topic="kettle lid")["videos"] and len(site.asked) == 3


def test_a_hit_far_down_the_search_is_read_when_its_title_names_the_topic(vault, site, monkeypatch):
    """The site listed the video with the answer below the ones that a call reads, and its title said what it holds."""
    entries = [{"id": _id(n), "title": f"Talk {n}"} for n in range(1, 21)]
    entries[17]["title"] = "The lid of my kettle fell off"
    site.listings["videos"] = ({}, entries)

    reply = _find(vault, topic="kettle lid", limit=10)

    assert [video["link"][-11:] for video in reply["videos"]] == [_id(n) for n in (*range(1, 9), 18, 9)]


def test_a_call_that_reads_fewer_videos_than_asked_says_so(vault, site, monkeypatch):
    """Defect: a call that asked for 40 videos read 16 and did not say that the number was cut."""
    site.listings["videos"] = ({}, [{"id": _id(n), "title": f"Talk {n}"} for n in range(1, 21)])
    monkeypatch.setattr(media_text, "read_text", lambda row, address, **_: media_text.TextRead(
        media_text.Details(title="A talk", published="2026-11-04"),
        media_text.Captions("automatic", "en", "video-language", _speech((60, "The kettle lid fell off.")))))

    note = _find(vault, topic="kettle lid", limit=40, read=True)["note"]

    assert "limit was 40" in note and "read=false" in note
    assert "limit was" not in _find(vault, topic="kettle lid", limit=3, read=True).get("note", "")


def test_the_reply_names_the_newest_statement_of_a_maker(vault, site, monkeypatch):
    """An answer from an older video, though the maker said something else since, in words that rank lower."""
    _maker_site(site, _channel(MAKER, "Big Maker", "@BigMaker", 5))
    dates = {_id(1): "2026-11-04", _id(2): "2026-12-18"}
    said = {_id(1): _speech((60, "Pegs, pegs, pegs will hold.")), _id(2): _speech((240, "The pegs broke."))}
    monkeypatch.setattr(media_text, "read_text", lambda row, address, **_: media_text.TextRead(
        media_text.Details(title="A talk", published=dates[address[-11:]]),
        media_text.Captions("automatic", "en", "video-language", said[address[-11:]])))

    reply = _find(vault, topic="pegs", maker="big maker", read=True)

    assert reply["passages"][0]["date"] == "2026-11-04"
    assert "2026-12-18" in reply["next_step"] and f"{_id(2)}, at=4:00" in reply["next_step"]
    assert "newest" not in _find(vault, topic="pegs", link=None, read=True).get("next_step", "")


@pytest.mark.parametrize(("topic", "old", "new", "others"), [
    ("price of ram", "the price of ram is up", "ram price is down", "one of them"),
    ("ice maker leaks", "the ice maker leaks", "a maker that leaks", "ice in the glass"),
    ("ram price drop prices", "the price of ram is up", "expect a drop for ram", "hello again")])
def test_the_newest_statement_is_not_an_old_one_that_holds_a_common_word_or_two_forms_of_one(
        vault, site, monkeypatch, topic, old, new, others):
    """The step named the passage of 2024 as the newest one, and the one of 2026 in the same reply said the reverse."""
    _maker_site(site, _channel(MAKER, "Big Maker", "@BigMaker", 5))
    site.lists(1, 2, 3, 4, 5, kind="uploads")
    talks = {_id(1): ("2024-01-01", old), _id(2): ("2026-01-01", new), **{_id(n): ("2025-01-01", others) for n in (3, 4, 5)}}
    monkeypatch.setattr(media_text, "read_text", lambda row, address, **_: media_text.TextRead(
        media_text.Details(title="A talk", published=talks[address[-11:]][0]),
        media_text.Captions("automatic", "en", "video-language", _speech((60, talks[address[-11:]][1])))))

    reply = _find(vault, topic=topic, maker="big maker", read=True)

    assert {"2024-01-01", "2026-01-01"} <= {passage["date"] for passage in reply["passages"]}
    assert "the newest dated one of the passages that match the most words of the topic, from 2026-01-01" in reply["next_step"]


def test_no_passage_is_never_reported_as_nothing_said(vault, site):
    """The words "nothing was said" for videos that the site did not give."""
    site.lists(1, 2, 3)
    site.videos = {_id(1): _speech((0, "Hello.")), _id(2): "withheld", _id(3): "none"}

    reply = _find(vault, topic="pegs", read=True)

    assert "Read 1 video, and no passage matches" in reply["user_summary"]
    assert {entry["link"][-11:]: entry["reason"] for entry in reply["not_read"]} == {
        _id(2): "the video could not be read now", _id(3): "no captions could be read for this video"}


def test_when_no_video_could_be_read_the_reply_says_it_knows_nothing(vault, site):
    site.lists(1)

    reply = _find(vault, topic="pegs", read=True)

    assert reply["outcome"] == "not_read" and "says nothing about what they hold" in reply["user_summary"]
    assert "try again later" in reply["next_step"]


@pytest.mark.parametrize("cause", ["no_network", "not_installed", "timeout", "extractor", "server_error", "rate_limited"])
def test_reads_that_all_fail_never_advise_another_word(vault, site, cause):
    """No video was read, and the reply asked the agent for another word that the maker would say."""
    site.lists(1, 2)
    site.videos = {_id(n): media_text.ReadFailed(cause) for n in (1, 2)}

    step = _find(vault, topic="pegs", read=True)["next_step"]

    assert "another word" not in step
    assert ("ten minutes" in step) if cause == "rate_limited" else step == video_research._NEXT[cause]


@pytest.mark.parametrize("cause", ["timeout", "server_error", "extractor", "no_network", "malformed"])
def test_slow_failures_keep_their_advice_and_let_the_next_call_reach_the_others(vault, site, monkeypatch, cause):
    """Six reads that failed slowly stood first in every call, so the ten good videos after them were never asked."""
    monkeypatch.setattr(video_research, "CALL_SECONDS", 1.0)
    monkeypatch.setattr(video_research, "RANK_SECONDS", 1.0)
    site.delay = 0.45
    site.lists(*range(1, 17))
    site.videos = {_id(n): media_text.ReadFailed(cause) if n < 7 else _speech((0, "The pegs held.")) for n in range(1, 17)}

    first = _find(vault, topic="pegs", read=True)
    site.delay = 0.0
    second = _find(vault, topic="pegs", read=True)

    assert first["videos_read"] == 0 and first["next_step"] == video_research._NEXT[cause]
    assert second["videos_read"] == 10


def test_slow_videos_after_old_failures_are_worth_the_same_call(vault, site, monkeypatch):
    """The failure of an earlier call gave its advice, although this call only ran out of time."""
    site.lists(1)
    site.videos = {_id(1): media_text.ReadFailed("extractor"), _id(2): _speech((0, "The pegs held."))}
    _find(vault, topic="pegs", read=True)
    monkeypatch.setattr(video_research, "CALL_SECONDS", 0.3)
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(1, 2)
    site.delay = 0.8

    reply = _find(vault, topic="pegs", read=True)

    assert reply["videos_read"] == 0 and "same arguments" in reply["next_step"]


def test_a_video_that_keeps_failing_does_not_call_for_the_same_call_again(vault, site, monkeypatch):
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    monkeypatch.setattr(video_research, "CALL_SECONDS", 1.0)
    monkeypatch.setattr(video_research, "RANK_SECONDS", 1.0)
    site.lists(1, 2, 3, 4)
    site.videos = {_id(1): _speech((0, "The pegs held.")), **{_id(n): media_text.ReadFailed("timeout") for n in (2, 3, 4)}}
    _find(vault, topic="pegs", read=True)
    site.delay = 0.7

    again = _find(vault, topic="pegs", read=True)

    assert again["videos_read"] == 1 and "same arguments" not in again["next_step"]
    assert len(again["not_read"]) == 3 and "time of this call" not in str(again["not_read"])


_STATES = [("read", None), ("no_captions", None), ("withheld", None), ("closed", None), ("not_asked", None),
           ("not_reached", None), *(("failed", cause) for cause in ("timeout", "no_network", "extractor")), ("failed_before", "malformed")]


@pytest.mark.parametrize("size", [1, 2, 3, 4])
def test_the_advice_follows_the_rules_for_every_set_of_outcomes(size):
    """Single cases passed while the next combination was wrong."""
    for chosen in itertools.combinations_with_replacement(_STATES, size):
        states = {state for state, _ in chosen}
        now = {cause for state, cause in chosen if state == "failed"}
        causes = now or {cause for state, cause in chosen if state == "failed_before" and "not_reached" not in states}
        for ended, refused in ((False, False), (True, False), (True, True)):
            if ("not_asked" in states and not ended) or (ended and not refused and not now):
                continue  # the asking ends for a refusal or for a failure of this call
            advice = video_research._advice([video_research._Outcome(*one) for one in chosen], ended=ended, refused=refused)
            said, about = advice or "", (chosen, ended, refused)
            assert "another word" not in said, about
            assert (advice is None) <= ("read" in states), about
            if refused:
                assert "ten minutes" in said and "same arguments" not in said, about
                continue
            assert ("same arguments" in said) == ("not_reached" in states and not ended and ("read" in states or not causes)), about
            follows = [cause for cause in causes if said.endswith(video_research._NEXT[cause])]
            assert len(follows) == (1 if causes and (ended or "read" not in states) else 0), about
            if states <= {"no_captions", "closed"}:
                assert said == "look for other videos", about


def test_every_video_has_one_outcome_and_this_call_comes_first():
    video = video_research.Video(_id(1))
    for kept, failed, earlier, waiting, ended, left, before in itertools.product(
            (None, "read", "no_captions", "withheld", "closed"), (None, "timeout"), (None, "no_network"), *[(False, True)] * 4):
        reading = video_research._Reading(
            waiting=collections.deque([video] if waiting else []), ended=ended, before=frozenset([video.id] if before else []),
            kept={video.id: video_research.Kept(kept)} if kept else {},
            failed={video.id: failed} if failed else {}, earlier={video.id: earlier} if earlier else {})
        found = video_research._outcome(video.id, reading, [video.id] if left and kept == "read" else [])

        expected = (("not_searched" if left and kept == "read" else kept, None) if kept else ("failed", failed) if failed else
                    ("not_asked", None) if waiting and ended else ("failed_before", earlier) if earlier else
                    ("withheld" if before else "not_reached", None))
        assert (found.state, found.cause) == expected
        assert kept == "read" or found.reason


@pytest.mark.parametrize("now", ["none", "withheld", "members"])
@pytest.mark.parametrize("cause", ["no_network", "server_error", "extractor"])
def test_an_answer_of_the_site_replaces_the_advice_of_an_old_failure(vault, site, cause, now):
    """The reply called the server offline although the site had just answered."""
    site.lists(1)
    site.videos = {_id(1): media_text.ReadFailed(cause)}
    _find(vault, topic="pegs", read=True)
    site.videos = {_id(1): now}

    reply = _find(vault, topic="pegs", read=True)

    assert video_research._NEXT[cause] not in reply["next_step"]
    assert "look for other videos" in reply["next_step"]


def test_the_videos_that_failed_get_their_turn_by_the_longest_wait(vault, site, monkeypatch):
    """The first ones of the list were asked in every call, and those that had recovered waited behind them."""
    site.lists(*range(1, 17))
    site.videos = {_id(n): media_text.ReadFailed("timeout") for n in range(1, 17)}
    _find(vault, topic="pegs", read=True)
    monkeypatch.setattr(video_research, "CALL_SECONDS", 1.0)
    monkeypatch.setattr(video_research, "RANK_SECONDS", 1.0)
    site.delay = 0.4
    site.videos.update({_id(n): _speech((0, "The pegs held.")) for n in range(7, 17)})

    read = [_find(vault, topic="pegs", read=True)["videos_read"] for _ in range(6)]

    assert read[-1] == 10


def test_a_withheld_video_behind_slow_failures_does_not_repeat_the_call(vault, site, monkeypatch):
    site.lists(*range(1, 9))
    site.videos = {_id(1): _speech((0, "The pegs held.")), _id(8): "withheld",
                   **{_id(n): media_text.ReadFailed("timeout") for n in range(2, 8)}}
    _find(vault, topic="pegs", read=True)
    monkeypatch.setattr(video_research, "CALL_SECONDS", 0.5)
    monkeypatch.setattr(video_research, "RANK_SECONDS", 1.0)
    site.delay = 0.4

    reply = _find(vault, topic="pegs", read=True)

    assert reply["videos_read"] == 1 and "same arguments" not in reply["next_step"]


def test_a_kept_failure_holds_no_captions_of_its_call(vault, site):
    site.lists(1, 2)
    site.videos = {_id(1): _speech((0, "The pegs held.")), _id(2): media_text.ReadFailed("timeout")}
    _find(vault, topic="pegs", read=True)

    assert [cause for _, cause in video_research._lanes(vault).failed.values()] == ["timeout"]


def test_an_agent_that_follows_the_advice_leaves_a_refusing_site_alone(vault, site):
    """Each reply said to call again with the same arguments, so an agent that did so asked a refusing site without end."""
    site.lists(*range(1, 17))

    steps = [_find(vault, topic="pegs", read=True)["next_step"] for _ in range(6)]

    assert all("ten minutes" in step and "same arguments" not in step for step in steps)


def test_a_few_removed_videos_do_not_read_as_a_refusal_of_the_server(vault, site, monkeypatch):
    """The same four removed videos, asked again, marked the site as refusing, and the next question read no video."""
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(*range(1, 17))
    site.videos = {_id(n): _speech((0, "The pegs held.")) for n in range(1, 17) if n % 4}
    replies = [_find(vault, topic="pegs", read=True) for _ in range(3)]

    site.lists(20, *range(21, 25))
    site.videos.update({_id(n): _speech((0, "The pegs held.")) for n in range(21, 25)})
    other = _find(vault, topic="pegs", read=True)

    assert all(reply["videos_read"] == 12 and "same arguments" not in reply["next_step"] for reply in replies)
    assert other["videos_read"] == 4


def test_a_caption_list_that_the_site_left_out_once_is_read_the_second_time(vault, site):
    site.lists(1)
    site.videos = {_id(1): ["none", _speech((0, "The pegs held."))]}

    assert _find(vault, topic="pegs", read=True)["passages"] and site.read == [_id(1)] * 2


def test_a_run_of_withheld_videos_ends_the_asking_and_the_next_call_goes_further(vault, site, monkeypatch):
    """The same three refused videos asked first in every call, so the readable ones after them are never reached."""
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(1, 2, 3, 4, 5)
    site.videos = {_id(4): _speech((0, "The pegs held.")), _id(5): _speech((0, "No."))}

    first = _find(vault, topic="pegs", read=True)
    asked_first = list(site.read)
    second = _find(vault, topic="pegs", read=True)

    assert set(asked_first) == {_id(1), _id(2), _id(3)}
    assert sum("not asked" in entry["reason"] for entry in first["not_read"]) == 2 and "again" in first["next_step"]
    assert site.read[len(asked_first)] == _id(4) and second["videos_read"] == 2


def test_a_readable_video_between_withheld_ones_keeps_the_asking_going(vault, site, monkeypatch):
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(1, 2, 3, 4, 5)
    site.videos = {_id(3): _speech((0, "The pegs held."))}

    _find(vault, topic="pegs", read=True)

    assert set(site.read) == {_id(n) for n in range(1, 6)}


def test_after_a_refused_run_the_next_call_tries_one_video_before_it_asks_for_more(vault, site, monkeypatch):
    """Every question asked a refusing site for several more videos, which keeps a refusal going."""
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(*range(1, 11))
    site.videos = {_id(n): _speech((0, "The pegs held.")) for n in range(5, 11)}
    _find(vault, topic="pegs", read=True)
    assert len(site.read) == 3  # and a withheld video is not read a second time

    refused = _find(vault, topic="pegs", read=True)
    assert len(site.read) == 4 and refused["videos_read"] == 0 and "not asked" in str(refused["not_read"])

    monkeypatch.setattr(video_research, "READS_AT_ONCE", 3)
    assert _find(vault, topic="pegs", read=True)["videos_read"] == 6


@pytest.mark.parametrize(("first", "advice"), [
    (media_text.ReadFailed("server_error"), "try again later"), (media_text.ReadFailed("timeout"), "try again in a moment"),
    ("none", "ten minutes"), ("withheld", "ten minutes"), (media_text.ReadFailed("rate_limited"), "ten minutes")])
def test_after_a_refusal_the_others_wait_until_the_site_gives_captions(vault, site, first, advice):
    """A first video that failed, or had no captions, opened the way for all the others of the call."""
    site.lists(1, 2, 3)
    _find(vault, topic="pegs", read=True)
    site.read.clear()
    site.lists(*range(11, 21))
    site.videos = {_id(11): first, **{_id(n): _speech((0, "The pegs held.")) for n in range(12, 21)}}

    reply = _find(vault, topic="pegs", read=True)

    assert set(site.read) == {_id(11)} and reply["videos_read"] == 0 and advice in reply["next_step"]


def test_a_failure_in_the_ten_minutes_keeps_its_own_advice_when_words_are_kept(vault, site):
    """An offline server was told that the site refuses it, because one video had been read before."""
    site.lists(12)
    site.videos = {_id(12): _speech((0, "The pegs held."))}
    _find(vault, topic="pegs", read=True)
    site.lists(1, 2, 3)
    _find(vault, topic="pegs", read=True)
    site.lists(11, 12)
    site.videos[_id(11)] = media_text.ReadFailed("no_network")

    step = _find(vault, topic="pegs", read=True)["next_step"]

    assert "answer from what was read" in step and "offline" in step and "ten minutes" not in step


def test_a_rate_limit_starts_the_ten_minutes(vault, site):
    site.lists(1)
    site.videos = {_id(1): media_text.ReadFailed("rate_limited")}
    _find(vault, topic="pegs", read=True)
    site.read.clear()
    site.lists(*range(11, 21))

    _find(vault, topic="pegs", read=True)

    assert set(site.read) == {_id(11)}


def test_a_members_video_in_the_ten_minutes_lets_the_next_one_be_asked(vault, site):
    site.lists(1, 2, 3)
    _find(vault, topic="pegs", read=True)
    site.lists(11, 12, 13)
    site.videos = {_id(11): "members", **{_id(n): _speech((0, "The pegs held.")) for n in (12, 13)}}

    assert _find(vault, topic="pegs", read=True)["videos_read"] == 2


def test_videos_that_read_as_captionless_do_not_hide_a_refusal(vault, site, monkeypatch):
    """Some refusals carry no mark. One such answer after every two marked ones kept the asking going through all sixteen."""
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(*range(1, 17))
    site.videos = {_id(n): "none" for n in range(3, 17, 3)}

    reply = _find(vault, topic="pegs", read=True)

    assert set(site.read) == {_id(n) for n in range(1, 5)} and "ten minutes" in reply["next_step"]


def test_videos_without_captions_lead_to_other_videos_and_not_to_other_words(vault, site):
    site.lists(1, 2)
    site.videos = {_id(1): "none", _id(2): "none"}

    assert _find(vault, topic="pegs", read=True)["next_step"] == "look for other videos"


def test_videos_for_members_do_not_read_as_a_refusal_of_the_server(vault, site, monkeypatch):
    """Three members' videos in a row ended the asking, and the readable one after them was never read."""
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(1, 2, 3, 4)
    site.videos = {**{_id(n): "members" for n in (1, 2, 3)}, _id(4): _speech((0, "The pegs held."))}

    reply = _find(vault, topic="pegs", read=True)

    assert reply["videos_read"] == 1 and len(site.read) == 4
    assert all("members" in entry["reason"] for entry in reply["not_read"])


def test_a_refused_read_never_replaces_kept_words(vault, row):
    """A read that the site refused ended after another call had kept the words, and erased them."""
    words = video_research.Kept(video_research.READ, lines="[0:00] The pegs held.")
    video_research._keep(vault, row, _id(1), words)

    assert video_research._keep(vault, row, _id(1), video_research.Kept(video_research.WITHHELD)) == words
    assert video_research.kept(vault, row, _id(1)) == words


def test_the_first_rate_limit_ends_the_asking(vault, site, monkeypatch):
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    site.lists(1, 2)
    site.videos = {_id(1): media_text.ReadFailed("rate_limited")}

    reply = _find(vault, topic="pegs", read=True)

    assert site.read == [_id(1)] and "limiting requests" in reply["not_read"][0]["reason"]


def test_the_time_bound_returns_what_was_read_and_the_next_call_reads_no_video_twice(vault, site, monkeypatch):
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    monkeypatch.setattr(video_research, "CALL_SECONDS", 0.5)
    site.delay = 0.35
    site.lists(1, 2, 3, 4)
    site.videos = {_id(n): _speech((0, f"The pegs held {n}.")) for n in range(1, 5)}

    first = _find(vault, topic="pegs", read=True)
    time.sleep(0.6)  # the read under way ends on its own thread
    monkeypatch.setattr(video_research, "CALL_SECONDS", 10)
    second = _find(vault, topic="pegs", read=True)

    assert first["videos_read"] < 4 and any("time of this call" in entry["reason"] for entry in first["not_read"])
    assert second["videos_read"] == 4 and sorted(site.read) == [_id(n) for n in range(1, 5)]


def test_the_words_around_a_minute(vault, site):
    site.videos = {_id(1): _speech((10, "Too early."), (910, "Before."), (962, "The pegs snapped."), (1070, "After."), (1200, "Too late."))}

    reply = _find(vault, link=f"https://youtu.be/{_id(1)}", at="16:02")

    assert reply["words"] == ["[15:10] Before.", "[16:02] The pegs snapped.", "[17:50] After."]


# --- the words of a topic -------------------------------------------------------------------------------------------


def _texts(videos: int, line: str) -> dict[str, str]:
    return {_id(n): _speech(*((second, line) for second in range(0, 300, 50))) for n in range(videos)}


def test_a_word_that_nearly_every_passage_holds_does_not_make_one_count():
    texts = {**_texts(4, "one of them"), _id(9): _speech((0, "the price of it"))}

    ranking = video_research.rank(texts, "price of")

    assert [passage.video for passage in ranking.passages] == [_id(9)] and ranking.too_common == ["of"]


def test_two_forms_of_one_word_in_a_topic_weigh_as_one():
    texts = {_id(1): _speech((0, "the price is up")), _id(2): _speech((0, "the ram is new"))}

    one, two = (video_research.rank(texts, topic).passages for topic in ("ram price", "ram price prices pricing"))

    assert one == two and [dict(passage.held) for passage in two] == [{"price": 1}, {"ram": 1}]
    videos = [video_research.Video(_id(1), title="Price"), video_research.Video(_id(2), title="Drop ram")]
    assert video_research.by_title(videos, "ram drop price prices pricing")[0].id == _id(2)


def test_common_words_count_when_the_topic_holds_no_other_or_few_videos_were_read():
    assert video_research.rank(_texts(4, "one of them"), "of").passages
    assert video_research.rank(_texts(3, "the memory"), "memory").too_common == []


@pytest.mark.parametrize(("asked", "said", "same"), [
    ("price", "pricing", True), ("ram", "rams", True), ("boards", "board", True), ("ram", "ramp", False),
    ("memory", "memorable", False), ("ev", "evs", True), ("pcs", "pc", True), ("a", "as", False), ("it", "item", False),
    ("camera", "came", False), ("screen", "scream", False), ("charger", "chart", False), ("1000xm5", "1000xm4", False),
    ("rtx4090", "rtx4080", False), ("5090", "5090s", True), ("10000", "1000", False)])
def test_forms_of_one_word_match(asked, said, same):
    assert video_research._same_word(asked, said) is same


def test_words_that_did_not_match_are_named_and_words_without_spaces_are_found():
    near = video_research.rank({_id(1): _speech((0, "My WH-1000XM4 hinge broke when he came home."))}, "1000XM5 hinge camera")
    unspaced = video_research.rank({_id(1): _speech((0, "今年显卡的价格会下降"))}, "显卡 价格 内存")

    assert near.passages and near.not_matched == ["1000xm5", "camera"]
    assert set(unspaced.passages[0].held) == {"显卡", "价格"} and unspaced.not_matched == ["内存"]


@pytest.mark.parametrize(("topic", "said", "other"), [
    ("कीमत", "फ़ोन की कीमत बढ़ गई", "कल मत आना दोस्तों"), ("पानी", "पानी गरम है", "फल पेन नाम"),
    ("দাম", "ফোনের দাম বেশি", "দূর আম"), ("விலை", "விலை குறைந்தது", "வலை இல்லை")])
def test_a_word_with_vowel_marks_stays_whole(topic, said, other):
    """The topic fell into its consonants, and a caption about something else came back as a passage."""
    ranking = video_research.rank({_id(1): _speech((0, said)), _id(2): _speech((0, other))}, topic)

    assert [passage.video for passage in ranking.passages] == [_id(1)]
    assert video_research.rank({_id(2): _speech((0, other))}, topic).not_matched == [topic]


_HOSTILE = {
    "one word": "x" * 500_000, "one word of marks": "a" + "\u0301\u0316" * 250_000, "many words": " ".join(f"w{n}" for n in range(70_000)),
    "words alike": " ".join("peg" + "abcdefghij"[n % 10] * (n % 60 + 1) + "s" for n in range(14_000)), "no spaces": "\u4ef7" * 500_000,
    "many lines": "\n[0:00] ".join(["x"] * 50_000), "long lines": "\n[0:00] ".join(["y" * 9_000] * 55)}


@pytest.mark.parametrize("text", _HOSTILE.values(), ids=_HOSTILE)
def test_no_text_of_a_stranger_makes_a_long_passage(text):
    """The clock is looked at between texts, so none of them may be long. The topic's words stand at the end."""
    lines = f"[0:00] {text} pegs tent"
    passages = video_research.cut(_id(1), lines, ["pegs", "tent", "\u4ef7"])

    assert max(len(passage.text) for passage in passages) <= video_research.MAX_WINDOW_CHARS
    assert "pegs" in "".join(passage.text for passage in passages if "pegs" in passage.held)
    assert sum(len(passage.text) for passage in passages) <= 4 * len(lines)


def test_an_endless_run_of_accents_of_a_stranger_costs_no_time():
    """Some versions of Python order such a run in quadratic time, which no deadline can interrupt."""
    began = time.monotonic()
    ranking = video_research.rank({_id(1): _speech((0, "pegs a" + "\u0301\u0316" * 200_000))}, "pegs")

    assert time.monotonic() - began < 5 and len(ranking.passages) == 1


def test_an_accent_written_apart_is_the_same_letter():
    assert video_research.words("cafe\u0301") == video_research.words("caf\u00e9")


def test_punctuation_of_a_script_without_spaces_ends_a_word():
    assert video_research.words("iPhone・電池、価格。") == ["iphone", "電池", "価格"]


def test_a_long_passage_without_spaces_keeps_the_name_that_it_was_chosen_for(vault, site):
    site.lists(1)
    site.videos = {_id(1): _speech((0, "今年价格会下降" * 200 + "我觉得iPhone的价格，" + "显卡" + "很贵" * 200))}

    assert "iPhone" in _find(vault, topic="iphone", read=True)["passages"][0]["text"]
    assert "显卡" in _find(vault, topic="显卡", read=True)["passages"][0]["text"]


def test_a_product_name_inside_a_script_without_spaces_is_found():
    assert video_research.rank({_id(1): _speech((0, "我觉得iPhone的价格会下降"))}, "iPhone").passages


@pytest.mark.parametrize(("topic", "said"), [
    ("wifi", "the Wi-Fi drops"), ("RTX4090 thermals", "the RTX 4090 runs hot"), ("price", "it is cheap"), ("内存 主板", "今年显卡的价格会下降")])
def test_a_reply_claims_what_matched_and_never_what_was_said(vault, site, topic, said):
    """Videos that spoke of Wi-Fi throughout were reported as never saying "wifi"."""
    site.lists(1)
    site.videos = {_id(1): _speech((0, said))}

    reply = _find(vault, topic=topic, read=True)

    assert reply["passages"] == [] and "as written" in reply["user_summary"] and "does not show that nobody" in reply["user_summary"]
    assert "words_not_said" not in reply and reply["words_not_matched_as_written"] == topic.casefold().split()
    assert "another spelling" in reply["next_step"]


@pytest.mark.parametrize("topic", ["显卡价格", "of 显卡价格"])
@pytest.mark.parametrize("videos", [1, 5])
def test_a_topic_without_spaces_that_was_not_matched_is_no_word_that_nobody_said(vault, site, topic, videos):
    """Every video spoke of graphics card prices, and the reply said that none held a word of the topic."""
    site.lists(*range(1, videos + 1))
    site.videos = {_id(n): _speech((0, "今年显卡的价格会下降")) for n in range(1, videos + 1)}

    whole = _find(vault, topic=topic, read=True)
    spaced = _find(vault, topic="显卡 价格", read=True)

    assert whole["passages"] == [] and whole["words_not_matched_as_written"] == topic.split()
    assert "does not show that nobody" in whole["user_summary"] and "space between whole words" in whole["next_step"]
    assert spaced["passages"]


def test_one_endless_word_of_a_stranger_costs_no_time(monkeypatch):
    """The stemmer's time grows with the square of a word's length, and no clock is checked inside one video."""
    stemmed: list[int] = []
    stem = video_research.bm25.stem_word
    monkeypatch.setattr(video_research.bm25, "stem_word", lambda word: stemmed.append(len(word)) or stem(word))
    endless = "pr" + "ay" * 260_000

    ranking = video_research.rank({_id(1): _speech((0, endless), (60, "the pricing"))}, "price")

    assert [passage.start for passage in ranking.passages] == [60] and max(stemmed) <= video_research.MAX_STEMMED_CHARS


def test_a_long_passage_keeps_the_word_that_it_was_chosen_for(vault, site):
    site.lists(1)
    site.videos = {_id(1): _speech((0, "so " * 600 + "the pegs held"))}

    text = _find(vault, topic="pegs", read=True)["passages"][0]["text"]

    assert "pegs" in text and text.startswith("…") and len(text) < video_research.MAX_PASSAGE_CHARS + 5


def test_a_long_passage_is_cut_around_the_word_that_counts_and_not_a_common_one(vault, site):
    """The excerpt began at "of", which every video says, and left out the word that the passage was chosen for."""
    site.lists(*range(1, 6))
    site.videos = {_id(n): text for n, text in enumerate(_texts(4, "one of them").values(), 1)}
    site.videos[_id(5)] = _speech((0, "of " + "so " * 600 + "the price held"))

    (passage,) = _find(vault, topic="price of", read=True)["passages"]

    assert "price" in passage["text"]


def test_filler_words_alone_make_no_passage_when_the_real_word_was_not_said(vault, site):
    """Five videos that never said "price" gave twelve passages of "one of them"."""
    site.lists(*range(1, 6))
    site.videos = {_id(n): text for n, text in enumerate(_texts(5, "one of them").values(), 1)}

    reply = _find(vault, topic="price of", read=True)

    assert reply["passages"] == [] and (reply["words_not_matched_as_written"], reply["words_too_common"]) == (["price"], ["of"])
    # The videos do hold "of", so the headline does not deny every word of the topic.
    assert 'hold "of"' in reply["user_summary"] and "No passage" not in reply["user_summary"]
    assert "another word" in reply["next_step"]


def test_one_video_gives_at_most_three_passages_that_do_not_overlap():
    ranking = video_research.rank({_id(1): _speech(*((second, "the pegs held") for second in range(0, 900, 10)))}, "pegs")

    starts = sorted(passage.start for passage in ranking.passages)
    assert len(starts) == 3 and all(later - earlier >= 45 for earlier, later in zip(starts, starts[1:], strict=False))


def test_matches_that_the_reply_does_not_hold_are_named_with_their_minute(vault, site):
    """Defect: a reply held the best passages, and nothing said that the videos hold more of them."""
    site.lists(1)
    site.videos = {_id(1): _speech(*((second, "the pegs held") for second in range(0, 300, 50)))}

    reply = _find(vault, topic="pegs", read=True)

    (video,) = reply["further_matches"]["minutes"]
    given = {passage["at"] for passage in reply["passages"]}
    assert reply["further_matches"]["count"] == len(video["at"]) == 3 and not given & set(video["at"])
    words = _find(vault, link=video["link"], at=video["at"][0])["words"]
    assert any("the pegs held" in line for line in words)


def test_a_long_video_does_not_crowd_out_the_others():
    """Three passages each of the longest talks filled the reply, and the short video with the answer was left out."""
    long = {_id(n): _speech(*((second, "the pegs the pegs held") for second in range(0, 900, 50))) for n in range(6)}

    ranking = video_research.rank({**long, _id(9): _speech((0, "the pegs snapped"))}, "pegs")

    assert len(ranking.passages) == video_research.MAX_PASSAGES
    places = [(passage.video, passage.start) for passage in (*ranking.passages, *ranking.further)]
    assert len(places) == len(set(places)) == 6 * 18 + 1  # every match is given or named, none twice
    assert {passage.video for passage in ranking.passages[:7]} == {*long, _id(9)}


# --- the kept captions -----------------------------------------------------------------------------------------------


def test_kept_captions_hold_nothing_of_the_question_and_leave_by_age_and_size(vault, site, monkeypatch, row):
    site.lists(1, 2)
    site.videos = {_id(1): _speech((0, "The pegs held.")), _id(2): _speech((0, "Hello."))}
    _find(vault, topic="secretword", read=True)
    folder = video_research.private_state.store(vault, video_research.STATE)
    files = sorted(folder.iterdir())
    assert len(files) == 2 and not any(b"secretword" in path.read_bytes() for path in files)

    old = time.time() - video_research.CAPTIONS_KEPT_SECONDS - 5
    os.utime(files[0], (old, old))
    video_research.sweep(vault)
    assert sorted(folder.iterdir()) == files[1:]
    monkeypatch.setattr(video_research, "MAX_STATE_BYTES", 1)
    video_research.sweep(vault)
    assert list(folder.iterdir()) == []


def test_a_broken_kept_file_is_read_again(vault, site, row):
    video_research._state_file(vault, row, _id(1)).write_text("{")
    assert video_research.kept(vault, row, _id(1)) is None


# --- where it is on, and what is recorded --------------------------------------------------------------------------------


def test_only_a_deployment_whose_row_is_on_lists_the_tool(monkeypatch):
    from evermatter import commands

    def listed(**options) -> bool:
        return "search_public_transcripts" in {command.name for command in commands.product_commands_for("mcp", **options)}

    assert listed() and not listed(cloud=True)
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "business"}))
    assert not listed()


@pytest.mark.parametrize("override", [
    {"routes": {"media-text": "off"}}, {"routes": {"media-text": "link-only"}}, {"hosts": {"youtube.com": "off"}},
    {"hosts": {"www.youtube.com": "off"}}])
def test_an_owner_who_turned_the_site_off_sends_it_no_question(vault, site, monkeypatch, override):
    """The search read the deployment's column alone, so a site that the owner had turned off was still searched."""
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "personal", **override}))

    assert not video_research.available()
    with pytest.raises(ValueError, match="VIDEO_SEARCH_UNAVAILABLE"):
        _find(vault, topic="tides")
    assert site.asked == []


@pytest.mark.parametrize("link", ["https://[a-private-word]/x", "https://a-private-word\u2100.test/x", "a-private.word]/["])
def test_a_link_that_no_parser_takes_is_refused_without_its_words(vault, site, link):
    """The parser's own error quotes the link, and both doors write an error to a log."""
    with pytest.raises(ValueError, match="INVALID_MAKER") as refused:
        _find(vault, topic="tides", maker=link)

    assert "private" not in str(refused.value) and refused.value.__context__ is None


def test_a_channel_link_with_a_hidden_line_end_names_no_channel(vault, site):
    with pytest.raises(ValueError, match="INVALID_MAKER"):
        _find(vault, topic="tides", maker=f"https://www.youtube.com/channel/{MAKER}%0A")


def test_captions_of_any_length_give_a_bounded_reply(vault, site):
    """One caption track with megabytes in a single minute filled the agent's context."""
    site.lists(1)
    site.videos = {_id(1): "\n".join(f"[0:{n % 60:02}] pegs {'x' * 200} {n}" for n in range(9000))}

    found = _find(vault, topic="pegs", read=True)
    around = _find(vault, link=_id(1), at="0:30")

    assert sum(map(len, around["words"])) <= video_research.MAX_AROUND_CHARS and "more" in around["note"]
    assert len(json.dumps(found)) < 20_000 and found["read_in_part"] == ["Talk 01"]


def test_passages_are_looked_for_within_a_time_whatever_the_captions_hold(vault, site, monkeypatch):
    """The words of strangers decided how long the server worked after the reads."""
    monkeypatch.setattr(video_research, "READS_AT_ONCE", 1)
    monkeypatch.setattr(video_research, "RANK_SECONDS", 0.0)
    monkeypatch.setattr(video_research, "CALL_SECONDS", 1.0)
    looked, cut = [], video_research.cut
    monkeypatch.setattr(video_research, "cut", lambda video, *rest: (looked.append(video), time.sleep(1.1), cut(video, *rest))[2])
    site.lists(1, 2)
    site.videos = {_id(n): _speech((0, "The pegs held.")) for n in (1, 2)}

    reply = _find(vault, topic="pegs", read=True)

    assert looked == [_id(1)] and reply["videos_read"] == 1 and len(reply["passages"]) == 1
    assert "too long" in reply["not_read"][0]["reason"]


def test_hidden_characters_in_captions_reach_no_agent(vault, site):
    """Text that the person cannot see can speak to the agent alone."""
    site.lists(1)
    site.videos = {_id(1): _speech((0, "The pegs\U000e0041\u202e\x1b held."))}

    text = _find(vault, topic="pegs", read=True)["passages"][0]["text"]

    assert "pegs" in text and all(c.isprintable() for c in text)


def test_calls_that_read_above_the_bound_are_refused_at_once_and_kept_words_are_not(vault, site, row):
    """Every waiting call holds a thread that the other tools need."""
    site.lists(1)
    site.videos = {_id(1): _speech((0, "The pegs held."))}
    _find(vault, link=_id(1), at="0:00")
    lanes = video_research._lanes(vault)
    for _ in range(video_research.CALLS_READING):
        assert lanes.calls.acquire(blocking=False)

    assert _find(vault, link=_id(2), at="0:00")["outcome"] == "not_searched"
    assert _find(vault, topic="pegs", read=True)["outcome"] == "not_searched" and site.asked == []
    assert _find(vault, link=_id(1), at="0:00")["outcome"] == "read"


def test_kept_captions_leave_by_age_when_nobody_searches_again(vault, row):
    video_research._keep(vault, row, _id(1), video_research.Kept(video_research.READ, lines="[0:00] Pegs."))
    path = video_research._state_file(vault, row, _id(1))
    old = time.time() - video_research.CAPTIONS_KEPT_SECONDS - 1
    os.utime(path, (old, old))

    link_acquisition._sweep_records(vault)

    assert not path.exists()


def test_a_returned_video_names_the_source_that_holds_it_and_claims_nothing_about_the_others(vault, site, monkeypatch):
    site.lists(1, 2)
    site.videos = {_id(n): _speech((5, "The pegs snapped in the cold.")) for n in (1, 2)}
    address = f"https://www.youtube.com/watch?v={_id(1)}"
    page = source_filing(vault, "a-saved-talk", "The pegs snapped.", url=address, captured="2026-02-01")
    index(vault, page)
    kept = duplicates.sources_by_url(vault, address)[0].sources[0].ref

    for reply in (video_research.find(vault, topic="pegs")["passages"], _find(vault, topic="pegs")["videos"]):
        assert {row["link"].split("&")[0].rsplit("=", 1)[-1].rsplit("/", 1)[-1].split("?")[0]: row.get("saved") for row in reply} \
            == {_id(1): kept, _id(2): None}

    assert "already has 1 of these videos in memory" in video_research.find(vault, topic="pegs")["user_summary"]
    assert "already has 1 of these videos in memory" in _find(vault, topic="pegs")["user_summary"]

    # A Source in a folder that the access file closes is not named, to the owner either.
    closed = vault / "Knowledge Base/_access.yaml"
    before = closed.read_text(encoding="utf-8") if closed.exists() else None
    closed.write_text("excluded:\n  - Sources\n", encoding="utf-8")
    for reply in (video_research.find(vault, topic="pegs"), _find(vault, topic="pegs")):
        assert "already has" not in reply["user_summary"] and kept not in str(reply)
    closed.unlink() if before is None else closed.write_text(before, encoding="utf-8")
    assert "already has 1" in video_research.find(vault, topic="pegs")["user_summary"]

    # One lookup answers for every video of a reply.
    lookups, paths_where = [], lexstore.LexicalStore.paths_where
    monkeypatch.setattr(lexstore.LexicalStore, "paths_where", lambda *asked: lookups.append(asked) or paths_where(*asked))
    for ask, rows in ((video_research.find, "passages"), (_find, "videos")):
        lookups.clear()
        reply = ask(vault, topic="pegs")[rows]
        assert len(reply) == 2 and len(lookups) == 1 and [row.get("saved") for row in reply].count(kept) == 1

    # A Source that a correction replaced is not named.
    with monkeypatch.context() as replaced:
        replaced.setattr(source_corrections, "silence", lambda _vault: SimpleNamespace(covers=lambda path: "a-saved-talk" in str(path)))
        for reply in (video_research.find(vault, topic="pegs"), _find(vault, topic="pegs")):
            assert "already has" not in reply["user_summary"] and kept not in str(reply)

    # An index that cannot answer, and a Source that the caller may not read, both name nothing.
    with monkeypatch.context() as unread:
        unread.setattr(duplicates, "readable_page", lambda *_: None)
        assert not any("saved" in row for row in video_research.find(vault, topic="pegs")["passages"])
    monkeypatch.setattr(lexstore, "source_urls_candidates", lambda *_: None)
    assert not any("saved" in row for row in video_research.find(vault, topic="pegs")["passages"])


def test_the_ledger_records_a_video_question_by_length_only():
    from evermatter import call_ledger

    def row_of(tool: str) -> dict:
        return call_ledger.build_row(
            sequence=1, prev_hash=call_ledger.GENESIS_HASH, request_id="request", tool=tool, outcome="ok", duration_ms=1.0,
            access="read", arguments={"topic": "tides", "maker": "a maker"} | ({"link": "https://example.test/x", "at": "1:00"} if tool != "bootstrap" else {}))["args"]

    assert all(set(shape) == {"len"} for shape in row_of("search_public_transcripts").values())
    assert "sha256" in row_of("bootstrap")["topic"]


@pytest.mark.parametrize("change", [
    {"page_bound": 0}, {"deployments": {"personal": "on", "hosted": "on", "business": "off"}}, {"moment_url": "https://example.test/{id}{seconds}"},
    {"channel_path": "/c/"}, {"handle_shape": "("}, {"pages": {}}, {"extra": 1}])
def test_a_row_with_a_broken_search_is_refused(change):
    entries = [registry.Entry(key=key, attributes=dict(value["attributes"]))
               for key, value in link_providers._pack_document()["entries"].items()]
    assert link_providers.parse(entries)
    entry = next(entry for entry in entries if "search" in entry.attributes)
    entry.attributes["search"] = {**entry.attributes["search"], **change}
    with pytest.raises(registry.RegistryError):
        link_providers.parse(entries)
