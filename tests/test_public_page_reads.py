"""The reviewed file of public page reads, and finding the read that fits a question."""

from __future__ import annotations

import pytest
import yaml

from evermatter import public_page_reads
from evermatter.public_page_reads import PACK, find, reads, site_of, sites
from evermatter.vocabulary import registry

# --- The shipped file ------------------------------------------------------------------------------------------------ #


def test_no_read_of_the_suppliers_account_is_open():
    account = [read for name, read in reads().items() if "account" in name.split("/")]

    assert account
    assert [read.name for read in account if read.open] == []


def test_no_read_that_guesses_about_a_person_or_finds_an_address_is_open():
    assert [read.name for read in reads().values() if read.open and ("age-gender" in read.name or "email" in read.name)] == []


def test_an_open_read_costs_at_most_one_credit_and_a_closed_one_says_why():
    assert [read.name for read in reads().values() if read.open and read.price > 1] == []
    assert [read.name for read in reads().values() if not read.open and not read.reason] == []


@pytest.mark.parametrize("option", ["allow_long_transcription", "download_media", "include_replies", "get_ad_details"])
def test_an_option_that_costs_more_than_one_credit_is_closed_everywhere(option):
    having = [read for read in reads().values() if option in read.options]

    assert having
    assert [read.name for read in having if not read.options[option].get("closed")] == []


def test_no_open_read_offers_a_trimmed_reply_or_speaks_of_one():
    """A trimmed reply can lack the values that a further read needs, and a description once advertised a closed option."""
    having = [read for read in reads().values() if read.open and "trim" in read.options]

    assert having
    assert [read.name for read in having if "trim" not in read.always and not read.options["trim"].get("closed")] == []
    assert [read.name for read in reads().values() if "trim option" in read.description or "trim=" in read.description] == []


def test_an_open_option_with_a_listed_rate_has_reviewed_one_read_terms():
    """Transcription options with a per-minute rate used to have no recorded flat-price terms."""
    unreviewed = [(read.name, name) for read in reads().values() if read.open for name, facts in read.options.items()
                  if not facts.get("closed") and any(isinstance(amount, str) for amount in facts.get("amounts", ()))
                  and not facts.get("price_note")]
    assert unreviewed == []


def test_what_a_reply_gives_is_an_option_of_the_reads_that_it_names():
    wrong = [
        (read.name, path, other) for read in reads().values() for path, give in read.gives.items()
        for other in give.get("reads", ()) if other not in reads() or give["option"] not in reads()[other].options]

    assert wrong == []


def test_the_next_page_uses_options_that_the_read_has():
    wrong = [
        (read.name, option) for read in reads().values()
        for option in [*read.next.get("take", {}), *filter(None, [read.next.get("count")]), *read.always]
        if option not in read.options or read.options[option].get("closed")]

    assert wrong == []


def test_no_text_that_a_person_can_see_names_the_supplier_its_cache_or_its_credits():
    shown = [text for site in sites().values() for text in (site.label, *site.hosts)]
    for name, read in reads().items():
        shown += [name, read.label, read.description, read.reason]
        for option, facts in read.options.items():
            shown += [option, facts["text"], facts.get("closed", ""), *facts.get("values", ())]
    # The account's own reads are closed, and their names say what they are about.
    words = [*public_page_reads.supplier(), "cache", " credits "]

    assert public_page_reads.supplier()
    assert [text for text in shown if any(word in text.casefold() for word in words)] == []


def test_every_option_has_a_text():
    assert [(read.name, option) for read in reads().values() for option, facts in read.options.items() if read.open and not facts["text"]] == []


def test_every_open_read_with_a_list_says_what_an_item_shows():
    assert [read.name for read in reads().values() if read.open and read.items and not read.fields] == []


def test_the_file_is_read_as_the_pure_yaml_loader_reads_it():
    assert public_page_reads._document() == yaml.safe_load(registry.pack_text(PACK))


# --- Finding a read --------------------------------------------------------------------------------------------------- #

BEST = [
    ("what do people say under this post https://www.reddit.com/r/gardening/comments/1abcde/first_tomatoes/", "/v1/reddit/post/comments"),
    ("comments on https://vm.tiktok.com/ZMabcdef/", "/v1/tiktok/video/comments"),
    ("https://fb.watch/abcdef comments", "/v1/facebook/post/comments"),
    ("transcript of https://www.youtube.com/watch?v=AbCdEfGhIjK", "/v1/youtube/video/transcript"),
    ("search reddit for espresso grinders", "/v1/reddit/search"),
]
AMONG_THE_EIGHT = [
    ("https://youtu.be/AbCdEfGhIjK", "/v1/youtube/video"),
    ("https://redd.it/1abcde", "/v1/reddit/post/comments"),
    ("https://www.instagram.com/reel/AbCdEfGhIjK/ what does she say in the video", "/v2/instagram/media/transcript"),
    ("threads https://www.threads.net/@someone/post/AbCdEf", "/v1/threads/post"),
    ("who is this https://www.linkedin.com/in/some-person", "/v1/linkedin/profile"),
    ("what do people on X say about standing desks", "/v1/twitter/search/posts"),
    ("latest tweets of a person", "/v1/twitter/user-tweets"),
    ("youtube videos about bread baking", "/v1/youtube/search"),
    ("replies to a comment on youtube", "/v1/youtube/video/comment/replies"),
    ("reviews of a tiktok shop product", "/v1/tiktok/shop/product/reviews"),
    ("posts of a linkedin company page", "/v1/linkedin/company/posts"),
    ("used bicycles for sale near me on facebook marketplace", "/v1/facebook/marketplace/search"),
    ("what is trending on github", "/v1/github/trending/repositories"),
    ("ads that a company runs on google", "/v1/google/company/ads"),
    ("bluesky posts of a user", "/v1/bluesky/user/posts"),
    ("pinterest ideas for a small kitchen", "/v1/pinterest/search"),
    ("search google for opening hours", "/v1/google/search"),
    ("instagram reels about pottery", "/v2/instagram/reels/search"),
]


@pytest.mark.parametrize(("question", "expected"), BEST)
def test_a_clear_question_finds_its_read_first(question, expected):
    assert find(question)[0].name == expected


@pytest.mark.parametrize(("question", "expected"), AMONG_THE_EIGHT)
def test_a_plain_question_finds_its_read_among_the_eight(question, expected):
    found = [read.name for read in find(question)]

    assert len(found) <= 8
    assert expected in found


def test_a_link_keeps_the_answer_to_its_site():
    assert {read.site.key for read in find("comments about a video on youtube https://redd.it/1abcde")} == {"reddit"}


def test_a_closed_read_is_never_found():
    assert all(read.open for read in find("find the email address of a creator and guess the age and gender", limit=300))


def test_words_that_fit_nothing_find_nothing():
    assert find("qwxzv") == []


def test_discovery_finds_a_spoken_reel_and_explains_the_thread_limit():
    """A plain question about speech missed the transcript, and a tweet result obscured the thread limit."""
    reel = "what did the speaker say on https://www.instagram.com/reel/abcd"
    thread = "show me the thread at https://x.com/club/status/1234"

    assert "/v2/instagram/media/transcript" in [read.name for read in find(reel)]
    best = find(thread)[0]
    assert best.name == "/v1/twitter/tweet" and "No read returns the whole X thread" in best.description


@pytest.mark.parametrize("words", ["whatever works", "that is not all", "the second one"])
def test_discovery_asks_for_a_subject_instead_of_guessing(words):
    """Contextless follow-ups previously returned unrelated reads from incidental words."""
    assert find(words) == []


@pytest.mark.parametrize(("link", "site"), [
    ("https://m.youtube.com/watch?v=AbCdEfGhIjK", "youtube"), ("youtu.be/AbCdEfGhIjK", "youtube"),
    ("https://old.reddit.com/r/gardening", "reddit"), ("https://x.com/someone", "twitter"),
])
def test_a_link_belongs_to_the_site_of_its_host(link, site):
    assert site_of(link) is sites()[site]


@pytest.mark.parametrize("link", ["https://example.org/post", "https://notreddit.com/r/gardening", "https://reddit.com.example.org/"])
def test_a_link_to_another_host_belongs_to_no_site(link):
    assert site_of(link) is None
