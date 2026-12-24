"""Web and email addresses in a page, found in one pass over it.

linkify-it 2.1's `match` copies the rest of the text and searches it again after every address it
finds, so a page of addresses costs the square of its length. For 2.1, this walks the one string by
position instead, with that release's own compiled patterns, keeps each search's next hit, and
reports the same spans. 2.2 and later scan in one pass themselves and report other spans, so an
install that has one keeps calling it: no install's results move.

Cutting the text into lines or words first would not report 2.1's spans. It looks for a bare host
only when a stricter test finds one somewhere in the text ahead, and that test does not accept
`example.com<`, so whether that is an address depends on text arbitrarily far away.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache

import linkify_it

#: The release whose scan is mirrored here. Delete the mirror, and call `match` for every install,
#: with the parser-version bump that raises the dependency to 2.2 or later: that release scans in
#: one pass itself, and its other spans change the results of pages already read.
_MIRRORED = linkify_it.__version__.startswith("2.1.")

#: Where a hit's leading character sits, then where its address starts and ends.
_Hit = tuple[int, int, int]

#: The scheme linkify-it writes in front of an address that names none.
_WEB, _MAIL = "http://", "mailto:"


@dataclass(frozen=True, slots=True)
class _Grammar:
    schema_here: re.Pattern[str]
    schema: re.Pattern[str]
    #: What must follow each schema name.
    tails: dict[str, re.Pattern[str]]
    domain_hint: re.Pattern[str]
    host_here: re.Pattern[str]
    host: re.Pattern[str]
    email_here: re.Pattern[str]
    email: re.Pattern[str]
    #: A run of the characters an email's name may hold.
    name_run: re.Pattern[str]


def _compile(source: str) -> re.Pattern[str]:
    return re.compile(source, re.IGNORECASE)


def _compile_here(source: str) -> re.Pattern[str]:
    """`source`, which opens with `(^|lead)`, for a `match` that reads its position as the start of
    the text, as linkify-it does right after an address."""
    if not source.startswith("(^|"):
        raise RuntimeError("linkify-it changed the shape of its patterns")
    return _compile("(|" + source[3:])


@cache
def _grammar() -> _Grammar:
    linkify = linkify_it.LinkifyIt()
    for schema in ("http:", "//", "mailto:"):
        linkify.test_schema_at("", schema, 0)  # Each schema compiles its pattern on first use.
    source = linkify.re
    web = _compile(source["http"].removeprefix("^"))
    return _Grammar(
        schema_here=_compile_here(source["schema_search"]),
        schema=_compile(source["schema_search"]),
        tails={
            "http:": web,
            "https:": web,
            "ftp:": web,
            "//": _compile(source["not_http"].removeprefix("^")),
            "mailto:": _compile(source["mailto"].removeprefix("^")),
        },
        domain_hint=_compile(source["host_fuzzy_test"]),
        host_here=_compile_here(source["link_no_ip_fuzzy"]),
        host=_compile(source["link_no_ip_fuzzy"]),
        email_here=_compile_here(source["email_fuzzy"]),
        email=_compile(source["email_fuzzy"]),
        name_run=_compile(f'(?:{source["src_email_name"]}|")+'),
    )


#: In a text with a lone surrogate the grammar's inner `^` can tell a slice from a position. No page
#: read from a UTF-8 file has one, and such a text goes to linkify-it.
_SURROGATE = re.compile(r"[\ud800-\udfff]")

#: A quote with something other than a quote after it: an email's name may start there.
_QUOTE_BEFORE_NAME = re.compile(r'"(?=[^"])')


def _hit(found: re.Match[str] | None) -> _Hit | None:
    return (found.start(), found.end(1), found.end()) if found else None


class _Scan:
    """One text's searches. `tail` is where the last address ended, and it only moves forward."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.grammar = _grammar()
        self._run_end = 0
        self._last_at = text.rfind("@")  # No email name can start at or after it.
        self._name_ahead = _ahead(self._first_name)
        #: Where the walk from each scheme name already walked ended.
        self._ends: dict[int, _Hit | None] = {}

    def _schema_hit(self, found: re.Match[str], tail: int) -> _Hit | None:
        name, at = found.group(2).lower(), found.end()
        # linkify-it's own refusal of `://` and `///`, which sees only the text from `tail` on.
        if name == "//" and at - tail >= 3 and self.text[at - 3] in ":/":
            return None
        rest = self.grammar.tails[name].match(self.text, at)
        return (found.start(), found.start(2), rest.end()) if rest and rest.end() > at else None

    def schema_address(self, tail: int) -> _Hit | None:
        """The first scheme address in the text from `tail` on."""
        here = self.grammar.schema_here.match(self.text, tail)
        if here and (hit := self._schema_hit(here, tail)):
            return hit
        # A refused name still holds its characters, so the walk goes on after them.
        return self._schema_from(here.end() if here else tail)

    def _first_name(self, start: int) -> _Hit | None:
        found = self.grammar.schema.search(self.text, start)
        return (found.start(), found.start(), found.end()) if found else None

    def _schema_from(self, start: int) -> _Hit | None:
        """The first address among `grammar.schema.finditer(text, start)`.

        Those matches do not overlap, so the names a walk sees depend on where it began: a walk
        that takes the `//` of `//http:` never offers the `http:`. A walk that reaches a name walked
        before goes on as that one did, so it takes the same end."""
        first = self._name_ahead(start)
        if first is None:
            return None
        walked: list[int] = []
        end = None
        for found in self.grammar.schema.finditer(self.text, first[0]):
            if found.start() in self._ends:
                end = self._ends[found.start()]
                break
            walked.append(found.start())
            if end := self._schema_hit(found, start):
                break
        self._ends.update(dict.fromkeys(walked, end))
        return end

    def hint_later(self, tail: int) -> _Hit | None:
        found = self.grammar.domain_hint.search(self.text, tail)
        return (found.start(), found.start(), found.end()) if found else None

    def host_here(self, tail: int) -> _Hit | None:
        return _hit(self.grammar.host_here.match(self.text, tail))

    def host_later(self, tail: int) -> _Hit | None:
        return _hit(self.grammar.host.search(self.text, tail))

    def email_here(self, tail: int) -> _Hit | None:
        """An email whose name opens at `tail`. One that spends the character at `tail` as its lead
        may be left to `email_later`, which starts at `tail` too."""
        if self._run_end <= tail:
            run = self.grammar.name_run.match(self.text, tail)
            self._run_end = run.end() if run else tail
        if not self.text.startswith("@", self._run_end):
            return None  # No name from here reaches an `@`, so spare the pattern the whole run.
        return _hit(self.grammar.email_here.match(self.text, tail))

    def email_later(self, tail: int) -> _Hit | None:
        """`grammar.email.search`, in linear time: it tries only the two places in each run of name
        characters before an `@` where a name can start, not every quote of a long run."""
        text, email = self.text, self.grammar.email
        if self._last_at < tail:
            return None
        for run in self.grammar.name_run.finditer(text, tail, self._last_at):
            start, at = run.span()
            if not text.startswith("@", at):
                continue
            # The name opens the run, after a character outside it, or follows a quote inside it.
            if start > tail and (found := email.match(text, start - 1)):
                return _hit(found)
            quote = _QUOTE_BEFORE_NAME.search(text, start, at)
            if quote and (found := email.match(text, quote.start())):
                return _hit(found)
        return None


def _ahead(search: Callable[[int], _Hit | None]) -> Callable[[int], _Hit | None]:
    """`search`, run again only once the scan has passed its last hit."""
    held: list[_Hit | None] = [(-1, -1, -1)]

    def at(tail: int) -> _Hit | None:
        if held[0] is not None and held[0][0] < tail:
            held[0] = search(tail)
        return held[0]

    return at


@cache
def _shared() -> linkify_it.LinkifyIt:
    return linkify_it.LinkifyIt()


def address_spans(text: str) -> Iterator[tuple[int, int]]:
    """The `(start, end)` of each address, in order, as `LinkifyIt().match(text)` reports them."""
    return ((start, end) for start, end, _url in addresses(text))


def addresses(text: str) -> Iterator[tuple[int, int, str]]:
    """The `(start, end, url)` of each address, in order, as `LinkifyIt().match(text)` reports them."""
    if not _MIRRORED or _SURROGATE.search(text):
        # From 2.2, `match` keeps nothing on the instance. 2.1 does, so each of its calls gets one.
        linkify = linkify_it.LinkifyIt() if _MIRRORED else _shared()
        yield from ((match.index, match.last_index, match.url) for match in linkify.match(text) or ())
        return
    scan = _Scan(text)
    hint_ahead = _ahead(scan.hint_later)
    host_ahead = _ahead(scan.host_later)
    email_ahead = _ahead(scan.email_later)
    tail = 0
    while tail < len(text):
        best, scheme = scan.schema_address(tail), ""
        hint = hint_ahead(tail)
        # linkify-it looks for a bare host only if something domain-like comes before the schema's address.
        if hint and (best is None or hint[0] < best[1]):
            host = scan.host_here(tail) or host_ahead(tail)
            if host and (best is None or host[1] < best[1]):
                best, scheme = host, _WEB
        email = scan.email_here(tail) or email_ahead(tail)
        if email and (best is None or (email[1], -email[2]) < (best[1], -best[2])):
            best, scheme = email, _MAIL
        if best is None:
            return
        yield best[1], best[2], scheme + text[best[1] : best[2]]
        tail = best[2]
