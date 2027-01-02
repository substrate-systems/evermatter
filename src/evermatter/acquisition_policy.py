"""What a link fetch is allowed to do, and what each failure means: the policy half of `link-acquisition`.

Pure functions over the `link-providers` pack, the deployment setting and the protocol signals of a fetch.
The runtime that fetches and files (`link_acquisition`) and the Cloud broker (`artifact_broker`) both read it, so a
personal server and a Cloud cell tell the same signals the same way. Nothing here reads page or error words to decide:
every branch is on a status code, a documented header, a parsed document or a closed cause.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

import protego

from . import client_artifacts as artifacts
from . import link_providers

SETTING_ENV = "EVERMATTER_LINK_ACQUISITION"
#: The agent token that `robots.txt` names this fetcher by, and the `User-Agent` that says what fetches and for whom.
AGENT_TOKEN = "Evermatter"
USER_AGENT = "Evermatter/1.0 (fetches one page for one person, on their request; +https://evermatter.ai)"
#: A text longer than this, in UTF-8 bytes, is not supplied with its original (`link-acquisition`): it is what a page holds.
MAX_SUPPLIED_TEXT_BYTES = artifacts.MAX_TRANSCRIPTION_BYTES
#: Episodes a feed answer lists.
MAX_FEED_EPISODES = 5
#: The longest `Retry-After` that a narrow retry waits for, and the most retries one fetch makes.
MAX_RETRY_AFTER_SECONDS = 30
MAX_RETRIES = 3
#: A fetch of robots.txt or tdmrep.json reads at most this much; a longer file is cut, as crawlers do.
POLICY_FILE_BYTES = 512 * 1024
#: The biggest transfer the small lane takes, on a personal server and in the Cloud broker. A bigger one waits for the large lane.
SMALL_LANE_BYTES = 25 * 1024 * 1024
#: The audio route may follow this many redirects; every other route keeps `client_artifacts.MAX_REDIRECTS`.
AUDIO_REDIRECTS = 6
#: The largest HTML page trafilatura reads in the serving process; a bigger original keeps the text state its engines give.
MAX_EXTRACT_HTML_BYTES = 2 * 1024 * 1024
# nosemgrep: ep-word-set -- the closed states a deployment setting may override a row to; the service implements exactly these.
_OVERRIDE_STATES = ("off", "link-only")
#: The reasons the service gives a caller in each closed case. One place, so a test and a reply read the same text.
REASON_PAYWALL = "behind a paywall"
REASON_ROBOTS = "the site asks not to be fetched"
REASON_TDM = "this site reserves its pages"
REASON_NO_TEXT = "the page has no main text to keep"
REASON_UNREAD = "the page could not be read"
REASON_OTHER_BYTES = "the file is not what the site says it is"


class SettingError(ValueError):
    """The deployment setting is malformed; the message names the field to change."""


@dataclass(frozen=True, slots=True)
class Setting:
    """The deployment's column and its overrides of a route or a host suffix."""

    column: str
    routes: Mapping[str, str]
    hosts: Mapping[str, str]


def default_column(cloud: bool = False) -> str:
    """This deployment's own column; `cloud` names a Cloud cell regardless of this process's env (the broker is not one)."""
    from .cloud_cell import cloud_mode_enabled

    return "hosted" if cloud or cloud_mode_enabled() else "personal"


def load_setting(environ: Mapping[str, str] | None = None) -> Setting:
    """The setting from `EVERMATTER_LINK_ACQUISITION`, a JSON object; unset gives this deployment's own column.

    Read at each fetch, so an operator's change takes effect without a release (cellctl renders the same value per cell).
    """
    from .cloud_cell import cloud_mode_enabled

    raw = (environ if environ is not None else os.environ).get(SETTING_ENV, "").strip()
    if not raw:
        return setting_from(None, cloud=cloud_mode_enabled())
    try:
        document = json.loads(raw)
    except ValueError as error:
        raise SettingError(f"{SETTING_ENV} is not JSON: set it to an object such as {{\"column\": \"hosted\"}}") from error
    return setting_from(document, cloud=cloud_mode_enabled())


def setting_from(document: object, *, cloud: bool = False) -> Setting:
    """The setting one parsed document gives: the same shape `load_setting` checks. None or `{}` gives the own column.

    The Cloud broker builds the cell's setting from the request body with this, so a request
    and an environment value mean the same thing to every verdict. `cloud` is the cell's own mode:
    a column whose reservation action is `record` belongs only to a personal install.
    """
    if document is None:
        document = {}
    if not isinstance(document, dict) or set(document) - {"column", "routes", "hosts"}:
        raise SettingError(f"{SETTING_ENV} takes only the keys column, routes and hosts")
    column = document.get("column", default_column(cloud))
    if column not in link_providers.COLUMNS:
        raise SettingError(f"{SETTING_ENV} column must be one of {', '.join(link_providers.COLUMNS)}")
    if cloud and link_providers.reservation_action(column) == "record":
        raise SettingError(
            f"{SETTING_ENV} column records a site's reservation, which a Cloud cell may not do; "
            "set the column to one whose reservation is link-only")
    return Setting(column, _overrides(document, "routes", lambda name: name in link_providers.routes()),
                   _overrides(document, "hosts", link_providers.is_host_suffix))


def _overrides(document: Mapping[str, Any], field: str, known) -> dict[str, str]:
    value = document.get(field, {})
    if not isinstance(value, dict) or not all(
        isinstance(name, str) and known(name) and state in _OVERRIDE_STATES for name, state in value.items()
    ):
        raise SettingError(
            f"{SETTING_ENV} {field} maps a known name to one of {', '.join(_OVERRIDE_STATES)}")
    return dict(value)


# --- Rows ---------------------------------------------------------------------------------------------------


def _suffix_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def item_of(url: str) -> link_providers.CanonicalAddress | None:
    """The one item that a link under a host row names, or None: no row, or an address of no item, such as a channel."""
    try:
        row = host_row((urlsplit(url).hostname or "").lower())
    except ValueError:
        return None
    return None if row is None else link_providers.canonical_address(row, url)


def host_row(host: str) -> link_providers.ProviderRow | None:
    """The host row whose suffix covers `host`: its domain and every subdomain."""
    host = host.lower()
    return next((row for row in link_providers.rows() if any(_suffix_matches(host, h) for h in row.hosts)), None)


def content_row(content_type: str | None) -> link_providers.ProviderRow | None:
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return next((row for row in link_providers.rows() if kind and kind in row.mime), None)


def fallback_row() -> link_providers.ProviderRow:
    return next(row for row in link_providers.rows() if row.fallback)


def row_for(host: str, content_type: str | None) -> link_providers.ProviderRow:
    """The row one response picks: the host's row, else the content type's, else the fallback.

    `host` is the host that served the response — after redirects, the final hop's — so a
    short link that lands on a listed host takes that host's row, on both fetch paths.
    """
    return host_row(host) or content_row(media_type(content_type)) or fallback_row()


@dataclass(frozen=True, slots=True)
class Verdict:
    """What a row's state is under this deployment: `on`, `off` or `link-only`, and the sentence that says why."""

    state: str
    reason: str | None


def host_override(host: str, setting: Setting) -> str | None:
    """The override state a `hosts` entry gives `host`, under the longest matching suffix, or None."""
    host = host.lower()
    longest = max((suffix for suffix in setting.hosts if _suffix_matches(host, suffix)), key=len, default=None)
    return setting.hosts.get(longest) if longest is not None else None


def _override(row: link_providers.ProviderRow, host: str, setting: Setting) -> str | None:
    return host_override(host, setting) or setting.routes.get(row.route or "")


def turned_down(host: str, setting: Setting) -> bool:
    """Whether an override of the owner names `host` or the way its pages are fetched. The column's own state is no override."""
    return _override(row_for(host, "text/html"), host, setting) is not None


def verdict(row: link_providers.ProviderRow, host: str, setting: Setting) -> Verdict:
    """The row's state in the setting's column, replaced by the most specific override that names it.

    The most specific host override is the longest matching suffix; an override can only turn
    a row `off` or `link-only`, so it never enables what the pack keeps closed.
    """
    state = _override(row, host, setting)
    if state is not None:
        return Verdict(state, "the operator of this service turned this kind of link " + ("off" if state == "off" else "to link-only"))
    state = row.state(setting.column)
    reason = row.reason if state != "on" else None
    return Verdict(state, reason or (None if state == "on" else "this service keeps only the link for this kind of address"))


def searchable(setting: Setting) -> tuple[link_providers.ProviderRow, ...]:
    """The rows whose videos this deployment can search: on in its column, and turned down by no override of the owner."""
    return tuple(row for row in link_providers.searchable(setting.column)
                 if all(verdict(row, host, setting).state == "on" for host in link_providers.searched_hosts(row)))


def any_route_on(setting: Setting, host: str) -> bool:
    """Whether some row could fetch a link on `host`: a host row that is on, or a content-type row that is on."""
    row = host_row(host)
    if row is not None:
        return verdict(row, host, setting).state == "on"
    return any(verdict(r, host, setting).state == "on" for r in link_providers.rows() if r.mime)


def largest_cap(setting: Setting, host: str) -> int:
    """The most bytes any row that could serve `host` allows: the cap the cell sends before it knows the content type."""
    row = host_row(host)
    candidates = [row] if row is not None else [r for r in link_providers.rows() if r.mime]
    return max((r.max_bytes for r in candidates if verdict(r, host, setting).state == "on"), default=0)


def request_cap(setting: Setting, host: str) -> int:
    """The `max_bytes` a request for a link on `host` carries: the matched row's cap where the request already names one.

    A host suffix names the row at request time; a link that no host row covers is matched by the response's content
    type after the request is sent, so the request carries the largest cap an `on` row allows, and the fetch gates
    narrow it to the row the response picks.
    """
    row = host_row(host)
    return row.max_bytes if row is not None else largest_cap(setting, host)


def response_cap(host: str, content_type: str | None) -> int | None:
    """The `max_bytes` of the row a response of `content_type` on `host` picks, or None when it picks none."""
    return row_for(host, content_type).max_bytes or None


def media_type(content_type: str | None) -> str | None:
    """The media type of a `Content-Type` value, without its parameters, lower-cased."""
    return (content_type or "").split(";", 1)[0].strip().lower() or None


def redirect_limit(content_type: str | None) -> int:
    """Redirects the final response may have taken: a podcast enclosure passes more measurement hops than a page does."""
    # `audio/` is the media-type registry's own top-level type, a closed set that the specification fixes.
    if (media_type(content_type) or "").startswith("audio/"):
        return AUDIO_REDIRECTS
    return artifacts.MAX_REDIRECTS


# --- robots.txt ---------------------------------------------------------------------------------------------


def robots_allows(status: int | None, body: bytes | None, url: str) -> str:
    """`allowed`, `disallowed` or `unavailable` for `url` under the origin's robots.txt (RFC 9309).

    A 2xx file is read for this agent's token. A 4xx status means the site publishes no rules, so everything is allowed.
    A 5xx status, or no answer at all, means the rules cannot be read now: the fetch waits and is not made.
    """
    if status is None or status >= 500:
        return "unavailable"
    if not 200 <= status < 300:
        return "allowed"
    # protego applies the RFC 9309 most-specific match with `*` and `$`; urllib.robotparser
    # on Python 3.11/3.12 ignores both and takes the first matching rule.
    parser = protego.Protego.parse((body or b"").decode("utf-8", errors="replace"))
    return "allowed" if parser.can_fetch(url, AGENT_TOKEN) else "disallowed"


# --- TDMRep -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Reservation:
    """A text and data mining reservation and where it was found: `tdmrep.json`, the response header or the page."""

    found_in: str
    location: str | None = None
    policy: str | None = None


def _location_matches(pattern: str, path: str) -> bool:
    """Whether a `tdmrep.json` location pattern covers `path`: a prefix, with `*` for any run and `$` for the end."""
    anchored = pattern.endswith("$")
    first, *rest = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not anchored or path == first
    for part in rest[:-1]:
        found = path.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    last = rest[-1]
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= position
    return path.find(last, position) >= 0


def tdm_rule(document: bytes | None, path: str) -> Reservation | None:
    """The reservation that the first `tdmrep.json` rule matching `path` makes, or None.

    Only a rule whose `location` pattern matches the URL applies; a rule for another path reserves nothing here.
    """
    if not document:
        return None
    try:
        rules = json.loads(document.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(rules, list):
        return None
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("location"), str):
            continue
        if not _location_matches(rule["location"], path):
            continue
        if _reserved(rule.get("tdm-reservation")):
            policy = rule.get("tdm-policy")
            return Reservation("tdmrep.json", rule["location"], policy if isinstance(policy, str) else None)
        return None
    return None


def _reserved(value: object) -> bool:
    """The protocol's value for a reservation: the number or the text `1`."""
    return value == 1 or value == "1"


def tdm_header(headers: Mapping[str, str]) -> Reservation | None:
    if _reserved(headers.get("tdm-reservation", "").strip()):
        return Reservation("response header", None, headers.get("tdm-policy"))
    return None


# The protocol tokens `_Markup` recognizes. The raw-byte precheck reads these same constants, so the
# cheap scan and the parser can never drift into two copies of the marker vocabulary.
TDM_META_NAME = "tdm-reservation"
JSON_LD_SCRIPT_TYPE = "application/ld+json"


class _Markup(HTMLParser):
    """Reads the two machine-readable parts of a page: its `tdm-reservation` meta tag and its JSON-LD blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tdm: Reservation | None = None
        self.json_ld: list[str] = []
        self._capture: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: (value or "") for name, value in attrs}
        if tag == "meta" and values.get("name", "").lower() == TDM_META_NAME and _reserved(values.get("content", "").strip()):
            self.tdm = self.tdm or Reservation("page", None, None)
        elif tag == "script" and values.get("type", "").split(";")[0].strip().lower() == JSON_LD_SCRIPT_TYPE:
            self._capture = []

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._capture.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._capture is not None:
            self.json_ld.append("".join(self._capture))
            self._capture = None


def read_markup(html: bytes) -> _Markup:
    """The page's `tdm-reservation` meta and JSON-LD markers, read over the whole page.

    A head can run to hundreds of KiB of inline CSS or JS, so a prefix would miss markers; a paywalled
    or reserved page must never be stored whole, and the row's cap bounds the parse, which the job thread runs.
    """
    parser = _Markup()
    raw = html.lower()
    if TDM_META_NAME.encode("ascii") in raw or JSON_LD_SCRIPT_TYPE.encode("ascii") in raw:
        parser.feed(html.decode("utf-8", errors="replace"))
        parser.close()
    return parser


# --- Paywall ------------------------------------------------------------------------------------------------


def _marks_paid(node: object, depth: int = 0) -> bool:
    """Whether a JSON-LD node, or a `@graph` or `hasPart` entry under it, sets `isAccessibleForFree` to false."""
    if depth > 8:
        return False
    if isinstance(node, list):
        return any(_marks_paid(item, depth + 1) for item in node)
    if not isinstance(node, dict):
        return False
    free = node.get("isAccessibleForFree")
    if free is False or (isinstance(free, str) and free.strip().lower() == "false"):
        return True
    return _marks_paid(node.get("@graph"), depth + 1) or _marks_paid(node.get("hasPart"), depth + 1)


def marked_paid(markup: _Markup) -> bool:
    """Whether the page's schema.org JSON-LD marks it as not free. A block that is not JSON says nothing."""
    for block in markup.json_ld:
        try:
            document = json.loads(block)
        except (ValueError, RecursionError):
            continue
        if _marks_paid(document):
            return True
    return False


# --- Feeds --------------------------------------------------------------------------------------------------


def feed_episodes(body: bytes) -> tuple[list[dict[str, str]], int] | None:
    """The first `MAX_FEED_EPISODES` episodes that an RSS or Atom feed offers over https, each with its title and the
    address of its file, and how many more episodes with a file it holds. None when the bytes are no feed."""
    from defusedxml import ElementTree
    from defusedxml.common import DefusedXmlException

    try:
        root = ElementTree.fromstring(body)
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        return None

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    kind = local(root.tag)
    if kind not in ("rss", "feed"):
        return None
    episodes: list[dict[str, str]] = []
    held = 0
    entries = root.iter() if kind == "feed" else root.iter("item")
    for element in entries:
        if kind == "feed" and local(element.tag) != "entry":
            continue
        title, url = "", None
        for child in element:
            name = local(child.tag)
            if name == "title" and not title:
                title = (child.text or "").strip()
            elif kind == "rss" and name == "enclosure":
                url = child.get("url")
            elif kind == "feed" and name == "link" and child.get("rel") == "enclosure":
                url = child.get("href")
        held += bool(url)
        if url and url.startswith("https://") and len(episodes) < MAX_FEED_EPISODES:
            episodes.append({"title": title[:200] or url, "enclosure_url": url})
    return episodes, held - len(episodes)


# --- Main text ----------------------------------------------------------------------------------------------


def main_text(html: bytes) -> str | None:
    """The page's main text by trafilatura, or None when it finds none.

    trafilatura gets decoded text, never bytes, so a page is read exactly as it was saved.
    """
    import trafilatura

    from . import page_text

    text = trafilatura.extract(page_text.decode(html), include_comments=False, include_tables=True, output_format="txt")
    return text.strip() if isinstance(text, str) and text.strip() else None


def text_fits(text: str) -> bool:
    """Whether the page of a Source holds `text` whole."""
    return artifacts.text_bytes(text) <= MAX_SUPPLIED_TEXT_BYTES


def room_with(text: str) -> int:
    """How many characters of a page that starts with `text` fit, whatever the further characters are."""
    return len(text) + (MAX_SUPPLIED_TEXT_BYTES - artifacts.text_bytes(text)) // 4  # a character takes at most 4 bytes


# --- Failures -----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Failure:
    """A fetch failure as the caller reads it: one closed outcome, why, what to do, and when to ask again."""

    outcome: str
    reason: str
    fix: str
    retry_after_ms: int | None = None
    diagnostics: Mapping[str, object] | None = None


_SAVE_TEXT = "save the text with content and keep url"
_TRY_LATER = "call save_source again later"


def retry_after_seconds(headers: Mapping[str, str], *, now: dt.datetime | None = None) -> int | None:
    """The seconds a `Retry-After` header asks for, in either of its two forms; None when it is absent or unreadable."""
    value = headers.get("retry-after", "").strip()
    if not value:
        return None
    if value.isascii() and value.isdigit():
        return int(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return max(0, int((when - (now or dt.datetime.now(dt.UTC))).total_seconds()))


def retryable(error: artifacts.SafeFetchError) -> float | None:
    """Seconds to wait before a narrow retry, or None when the error is not one: a reset, or a 429 or 503 within 30 s."""
    if error.cause == "reset":
        return 1.0
    if error.cause == "status" and error.status in (429, 503):
        wait = retry_after_seconds(error.headers)
        if wait is not None and wait <= MAX_RETRY_AFTER_SECONDS:
            return float(wait)
    return None


def classify(error: artifacts.SafeFetchError, *, cap: int | None = None) -> Failure:
    """The outcome of a failed fetch, from its closed cause, status and signal headers."""
    cause, status, headers = error.cause, error.status, error.headers
    if cause == "status":
        if status == 401 or "www-authenticate" in headers:
            return Failure("refused", "the page needs a login", f"Evermatter fetches public pages only; {_SAVE_TEXT}")
        if status == 403 and headers.get("cf-mitigated", "").lower() == "challenge":
            return Failure("failed", "the site asked for a bot check", f"Evermatter does not solve bot checks; open the page yourself and {_SAVE_TEXT}")
        if status == 403:
            return Failure("failed", "the site is refusing automated access", f"open the page yourself and {_SAVE_TEXT}")
        if status in (404, 410):
            return Failure("failed", "the item is gone", "check the address, or give a different one")
        if status in (429, 503) and "retry-after" in headers:
            seconds = retry_after_seconds(headers)
            return Failure("failed", "the site is throttling requests", "call save_source again after the wait",
                           None if seconds is None else seconds * 1000)
        if status == 451:
            return Failure("refused", "the site blocks this address for legal reasons", f"{_SAVE_TEXT}, or give a different address")
        if status >= 500:
            seconds = retry_after_seconds(headers)
            return Failure("failed", "the site had an error; try again later", "call save_source again after the wait",
                           (seconds or 60) * 1000, diagnostics={"status": status})
        return Failure("unclassified", "the site answered with an unexpected status", "check the address, or try again later",
                       diagnostics={"status": status})
    if cause == "too_large":
        named = f"the {cap // (1024 * 1024)} MiB limit for this kind of link" if cap else "the size limit for this kind of link"
        return Failure("refused", f"the file is over {named}", f"give a smaller file, or {_SAVE_TEXT}")
    if cause == "dns":
        return Failure("failed", "address not found", "check the address, or give a different one")
    if cause == "not_public":
        return Failure("refused", "the address is not a public one", "give the item's public web address")
    if cause == "redirects":
        return Failure("failed", "the address redirects too many times", "give the final address of the item")
    if cause == "downgrade":
        return Failure("refused", "the link redirects to a plain http address", "give the item's https address")
    if cause == "timeout":
        return Failure("failed", "try again later", _TRY_LATER, 60_000)
    if cause == "tls":
        return Failure("failed", "the site's secure connection failed", "check the address, or give a different one")
    if cause == "reset":
        return Failure("failed", "the site closed the connection", _TRY_LATER, 60_000)
    if cause == "robots":
        return Failure("refused", REASON_ROBOTS, f"{_SAVE_TEXT}, or give a different address")
    if cause == "robots_unavailable":
        return Failure("failed", "the site's fetch rules could not be read; try again later", _TRY_LATER, 60_000)
    if cause == "not_expected":
        return Failure("failed", "the address did not serve the expected content", "check that the address names the file itself")
    if cause == "busy":
        return Failure("failed", "the service is busy; call again", "call save_source again shortly", 30_000)
    if cause == "restarted":
        return Failure("failed", "the service restarted; call again", "call save_source again", 5_000)
    return Failure("unclassified", "the fetch failed for a reason the service cannot name", "try again later",
                   diagnostics={"code": error.code, "cause": cause})
