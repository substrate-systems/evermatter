"""link-acquisition policy: the decisions a fetch takes from rows, a setting, site rules and protocol signals.

The MCP-level cases in `test_link_acquisition.py` prove the saved outcomes. These cases cover the branches that
a local origin cannot reach cheaply: a host that no fetch should reach, a malformed setting, a hostile feed.
"""

from __future__ import annotations

import datetime as dt

import pytest

from evermatter import acquisition_policy as policy
from evermatter import client_artifacts as artifacts


def _setting(column: str = "personal", routes: dict | None = None, hosts: dict | None = None) -> policy.Setting:
    return policy.Setting(column, routes or {}, hosts or {})


# --- rows and the setting -----------------------------------------------------------------------------------


def test_a_host_row_covers_its_domain_and_subdomains_and_not_a_longer_name() -> None:
    assert policy.host_row("substack.com") is policy.host_row("writer.substack.com")
    assert policy.host_row("notsubstack.com") is None


def test_the_host_row_decides_before_the_content_type_row() -> None:
    row = policy.host_row("writer.substack.com")

    assert policy.verdict(row, "writer.substack.com", _setting("hosted")).state == "link-only"
    assert policy.verdict(row, "writer.substack.com", _setting("personal")).state == "on"
    assert policy.content_row("text/html; charset=utf-8").route == "page-capture"
    assert policy.fallback_row().state("personal") == "link-only"


def test_the_business_column_keeps_only_the_link_for_every_content_type_row() -> None:
    rows = [policy.content_row(kind) for kind in ("text/html", "application/pdf", "audio/mpeg", "application/rss+xml")]

    assert {policy.verdict(row, "example.org", _setting("business")).state for row in rows} == {"link-only"}


@pytest.mark.parametrize("column", ["personal", "hosted", "business"])
def test_a_video_platform_link_keeps_only_the_link_on_every_deployment(column: str) -> None:
    """Their pages answer a fetch with a consent wall or a bot check, so the pack names no route that fetches."""
    row = policy.host_row("www.tiktok.com")

    assert row is not None
    assert row is policy.host_row("vm.tiktok.com")
    assert policy.host_row("nottiktok.com") is None

    verdict = policy.verdict(row, "www.tiktok.com", _setting(column))

    assert verdict.state == "link-only"
    assert verdict.reason == ("Links from this site are saved as links. For a video, save it with the app's own "
                            "save or download, then upload the file.")


@pytest.mark.parametrize("column", ["personal", "hosted", "business"])
def test_an_unlicensed_copy_site_keeps_only_the_link_on_every_deployment(column: str) -> None:
    """A copy from an unlawful source falls outside private copying, so no deployment fetches from these hosts."""
    row = policy.host_row("sci-hub.se")

    assert row is not None
    assert row is policy.host_row("libgen.is") is policy.host_row("annas-archive.org")

    verdict = policy.verdict(row, "sci-hub.se", _setting(column))

    assert verdict.state == "link-only"
    assert verdict.reason == "This site shares copies without the rights holders' permission, so only the link is saved."


@pytest.mark.parametrize(("column", "state"), [("personal", "on"), ("hosted", "link-only"), ("business", "link-only")])
def test_a_youtube_link_is_read_by_the_resolver_on_a_personal_server_and_keeps_only_the_link_elsewhere(
    column: str, state: str,
) -> None:
    """`youtube.com` and `youtu.be` are their own `media-text` row: a hosted or business cell has no resolver."""
    row = policy.host_row("www.youtube.com")

    assert row is not None
    assert row is policy.host_row("youtu.be") is not policy.host_row("www.tiktok.com")
    assert row.route == "media-text"
    assert policy.host_row("notyoutube.com") is None

    verdict = policy.verdict(row, "www.youtube.com", _setting(column))

    assert verdict.state == state
    if state == "link-only":
        assert verdict.reason == ("Links from this site are saved as links. For a video, save it with the app's own "
                                "save or download, then upload the file.")


def test_an_override_for_a_host_beats_an_override_for_a_route() -> None:
    row = policy.content_row("text/html")
    setting = _setting(routes={"page-capture": "off"}, hosts={"example.org": "link-only"})

    assert policy.verdict(row, "www.example.org", setting).state == "link-only"


def test_the_cap_a_request_carries_is_the_matched_rows() -> None:
    """Where the address names its row the request cap is that row's; elsewhere the largest an `on` row allows."""
    assert policy.request_cap(_setting("personal"), "writer.substack.com") == 25 * 1024 * 1024
    assert policy.request_cap(_setting("personal"), "example.org") == 200 * 1024 * 1024
    assert policy.request_cap(_setting("business"), "example.org") == 0


def test_the_cap_a_failure_names_is_the_picked_rows() -> None:
    """The row the response picks names the cap in a `too_large` refusal, the same row the gate enforces."""
    assert policy.response_cap("example.org", "application/rss+xml") == 5 * 1024 * 1024
    assert policy.response_cap("example.org", "application/pdf") == 100 * 1024 * 1024
    assert policy.response_cap("writer.substack.com", "text/html") == 25 * 1024 * 1024
    assert policy.response_cap("example.org", "application/octet-stream") is None


@pytest.mark.parametrize("raw", [
    "not json",
    '{"colour": "hosted"}',
    '{"column": "enterprise"}',
    '{"routes": {"page-capture": "on"}}',
    '{"routes": {"teleport": "off"}}',
    '{"hosts": {"Example.ORG": "off"}}',
])
def test_a_malformed_setting_is_refused_and_names_what_to_change(raw: str) -> None:
    with pytest.raises(policy.SettingError, match=policy.SETTING_ENV):
        policy.load_setting({policy.SETTING_ENV: raw})


def test_an_unset_setting_selects_the_personal_column(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evermatter.cloud_cell.cloud_mode_enabled", lambda: False)

    assert policy.load_setting({}).column == "personal"


def test_a_cloud_cell_refuses_a_column_that_records_a_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a personal install may keep a reserved page; a hand-set Cloud environment cannot select that column."""
    monkeypatch.setattr("evermatter.cloud_cell.cloud_mode_enabled", lambda: True)

    with pytest.raises(policy.SettingError, match=policy.SETTING_ENV):
        policy.load_setting({policy.SETTING_ENV: '{"column": "personal"}'})


# --- robots.txt and TDMRep ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("status", "body", "expected"), [
    (404, None, "allowed"),
    (503, None, "unavailable"),
    (None, None, "unavailable"),
    (200, b"User-agent: *\nDisallow: /private\n", "disallowed"),
    (200, b"User-agent: Evermatter\nDisallow: /private\n", "disallowed"),
    (200, b"User-agent: SomeOtherBot\nDisallow: /\n", "allowed"),
])
def test_robots_txt_decides_from_its_status_and_the_agent_token(status, body, expected) -> None:
    assert policy.robots_allows(status, body, "https://example.org/private/post") == expected


@pytest.mark.parametrize(("pattern", "path", "covers"), [
    ("/audio/", "/audio/e1.mp3", True),
    ("/audio/", "/video/e1.mp4", False),
    ("/audio/*.mp3", "/audio/show/e1.mp3", True),
    ("/audio/*.mp3", "/audio/show/e1.wav", False),
    ("/index.html$", "/index.html", True),
    ("/index.html$", "/index.html/extra", False),
    ("/", "/anything", True),
])
def test_a_tdmrep_rule_covers_only_the_paths_its_location_pattern_matches(pattern, path, covers) -> None:
    document = f'[{{"location": "{pattern}", "tdm-reservation": 1}}]'.encode()

    assert (policy.tdm_rule(document, path) is not None) is covers


def test_the_first_tdmrep_rule_that_matches_the_path_decides() -> None:
    document = b'[{"location": "/open/", "tdm-reservation": 0}, {"location": "/", "tdm-reservation": 1}]'

    assert policy.tdm_rule(document, "/open/page") is None
    assert policy.tdm_rule(document, "/closed/page").found_in == "tdmrep.json"


def test_a_tdmrep_document_that_is_not_a_rule_list_reserves_nothing() -> None:
    assert policy.tdm_rule(b'{"location": "/", "tdm-reservation": 1}', "/page") is None
    assert policy.tdm_rule(b"<html>not json</html>", "/page") is None


def test_a_tdm_meta_tag_in_the_page_is_a_reservation() -> None:
    markup = policy.read_markup(b'<html><head><meta name="tdm-reservation" content="1"></head></html>')

    assert markup.tdm.found_in == "page"


# --- paywall and feeds --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("block", "paid"), [
    ('{"isAccessibleForFree": true}', False),
    ('{"@type": "Article", "hasPart": {"isAccessibleForFree": false}}', True),
    ("not json at all", False),
])
def test_only_a_json_ld_block_that_marks_the_page_as_not_free_counts_as_a_paywall(block, paid) -> None:
    page = f'<script type="application/ld+json">{block}</script>'.encode()

    assert policy.marked_paid(policy.read_markup(page)) is paid


def test_a_block_that_is_not_json_does_not_hide_a_later_paywall_marker() -> None:
    page = (b'<script type="application/ld+json">{broken</script>'
            b'<script type="application/ld+json">{"isAccessibleForFree": false}</script>')

    assert policy.marked_paid(policy.read_markup(page)) is True


def test_the_markup_parse_covers_the_whole_page() -> None:
    """A head of inline CSS or JS never hides a marker: a paywalled or reserved page is never stored whole."""
    padding = b"<script>" + b"x" * (300 * 1024) + b"</script>"
    json_ld = padding + b'<script type="application/ld+json">{"isAccessibleForFree": false}</script>'
    meta = padding + b'<meta name="tdm-reservation" content="1">'

    assert policy.marked_paid(policy.read_markup(json_ld)) is True
    assert policy.read_markup(meta).tdm is not None
    plain = policy.read_markup(padding + b"<article>plain reporting</article>")
    assert plain.tdm is None and policy.marked_paid(plain) is False


def test_an_atom_feed_lists_its_episodes_from_enclosure_links() -> None:
    feed = (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>One</title>'
            b'<link rel="enclosure" href="https://example.org/one.mp3"/></entry></feed>')

    assert policy.feed_episodes(feed) == [{"title": "One", "enclosure_url": "https://example.org/one.mp3"}]


def test_a_feed_item_whose_enclosure_is_not_https_is_left_out() -> None:
    feed = b'<rss><channel><item><title>One</title><enclosure url="http://example.org/one.mp3"/></item></channel></rss>'

    assert policy.feed_episodes(feed) == []


def test_a_feed_that_declares_an_entity_expansion_is_not_read() -> None:
    bomb = (b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
            b"<rss><channel><item><title>&b;</title></item></channel></rss>")

    assert policy.feed_episodes(bomb) is None
    assert policy.feed_episodes(b"<html><body>not a feed</body></html>") is None


# --- failures -----------------------------------------------------------------------------------------------


def _error(cause: str, status: int | None = None, **headers: str) -> artifacts.SafeFetchError:
    return artifacts.SafeFetchError("SAFE_FETCH_FAILED", "x", cause=cause, status=status, headers=headers)


@pytest.mark.parametrize(("error", "outcome", "reason"), [
    (_error("status", 401), "refused", "the page needs a login"),
    (_error("status", 403, **{"www-authenticate": "Basic"}), "refused", "the page needs a login"),
    (_error("status", 403, **{"cf-mitigated": "challenge"}), "failed", "the site asked for a bot check"),
    (_error("status", 404), "failed", "the item is gone"),
    (_error("status", 451), "refused", "the site blocks this address for legal reasons"),
    (_error("dns"), "failed", "address not found"),
    (_error("not_public"), "refused", "the address is not a public one"),
    (_error("redirects"), "failed", "the address redirects too many times"),
    (_error("timeout"), "failed", "try again later"),
    (_error("tls"), "failed", "the site's secure connection failed"),
    (_error("busy"), "failed", "the service is busy; call again"),
    (_error("restarted"), "failed", "the service restarted; call again"),
])
def test_a_failure_maps_to_one_closed_outcome_from_its_signal(error, outcome, reason) -> None:
    failure = policy.classify(error)

    assert (failure.outcome, failure.reason) == (outcome, reason)


@pytest.mark.parametrize("error", [
    _error("dns"), _error("status", 404), _error("tls"), _error("timeout"), _error("status", 503),
    _error("status", 418), _error("not_expected"), _error("no such cause")])
def test_a_link_that_does_not_open_says_how_to_keep_the_address(error) -> None:
    # Failure caught: the agent kept a recap of two offers without their addresses, because no reply said they were lost.
    fix = policy.classify(error).fix

    assert "nothing holds it yet" in fix and "as content with a source_kind" in fix


def test_a_status_with_no_known_signal_is_unclassified_and_keeps_its_diagnostics() -> None:
    failure = policy.classify(_error("status", 418))

    assert failure.outcome == "unclassified" and failure.diagnostics == {"status": 418}


def test_a_file_over_its_cap_is_refused_naming_the_cap() -> None:
    failure = policy.classify(_error("too_large"), cap=100 * 1024 * 1024)

    assert failure.outcome == "refused" and "100 MiB" in failure.reason


def test_a_throttle_reports_its_wait_in_milliseconds_in_either_retry_after_form() -> None:
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    assert policy.retry_after_seconds({"retry-after": "120"}) == 120
    assert policy.retry_after_seconds({"retry-after": "Thu, 01 Jan 2026 00:02:00 GMT"}, now=now) == 120
    assert policy.classify(_error("status", 429, **{"retry-after": "120"})).retry_after_ms == 120_000


@pytest.mark.parametrize(("error", "wait"), [
    (_error("reset"), 1.0),
    (_error("status", 503, **{"retry-after": "5"}), 5.0),
    (_error("status", 429, **{"retry-after": "31"}), None),
    (_error("status", 503), None),
    (_error("status", 500, **{"retry-after": "1"}), None),
    (_error("timeout"), None),
])
def test_only_a_reset_or_a_short_throttle_is_retried(error, wait) -> None:
    assert policy.retryable(error) == wait
