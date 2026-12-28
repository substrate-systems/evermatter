"""The reads of public pages in the shipped `public-page-reads.yaml`, and which of them fit what a person looks for.

The file says for each read what it costs, whether it is open and how its reply is laid out. This module names no
site, read or field. It loads the file when it is first needed, because most sessions never read a page.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

import yaml

from . import bounded_yaml, link_providers
from .vocabulary import registry

PACK = "public-page-reads.yaml"
#: How many reads one search answers with.
FOUND = 8
#: How much a word counts in a read's name, summary and site, against one in its description.
_HEAD_WEIGHT = 3
_LINK = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[^\s<>\"')\]]*)?", re.IGNORECASE)
_WORD = re.compile(r"[a-z]+|[0-9]+")
_CASE_CHANGE = re.compile(r"(?<=[a-z])(?=[A-Z])")
# These shapes are the option types declared in the pack.
_SHAPES = {"integer": r"[+-]?[0-9]+", "number": r"[+-]?[0-9]+(?:\.[0-9]+)?", "boolean": "true|false"}


@dataclass(frozen=True, slots=True)
class Site:
    key: str
    label: str
    hosts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Read:
    """One read of the supplier. The header of the file says what each attribute means."""

    name: str
    label: str
    description: str
    site: Site
    open: bool
    #: Why a closed read is closed.
    reason: str
    price: int
    options: Mapping[str, Mapping[str, Any]]
    always: Mapping[str, str]
    items: tuple[str, ...]
    fields: tuple[str, ...]
    #: The field of an item that says when it is said, for the lines of a transcript.
    time: str | None
    replies: str | None
    gives: Mapping[str, Mapping[str, Any]]
    next: Mapping[str, Any]
    total: str | None
    discovery: tuple[str, ...] = ()
    plain: tuple[str, ...] = ()


@cache
def _document() -> Mapping[str, Any]:
    # The C loader is the same safe schema; the pure Python one needs seconds for a file of this size.
    loaded = bounded_yaml.load(registry.pack_text(PACK), getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    if loaded.get("schema_version") != 1:
        raise registry.RegistryError(f"shipped {PACK}: schema_version must be 1")
    return loaded


@cache
def sites() -> Mapping[str, Site]:
    return MappingProxyType({
        key: Site(key, value["label"], tuple(value["hosts"])) for key, value in _document()["sites"].items()})


@cache
def reads() -> Mapping[str, Read]:
    """Every read by the supplier's name for it, the closed ones too, in the order of the file."""
    return MappingProxyType({name: _read(name, entry) for name, entry in _document()["entries"].items()})


def _read(name: str, entry: Mapping[str, Any]) -> Read:
    one = entry["attributes"]
    return Read(
        name=name, label=entry["label"], description=" ".join(filter(None, (entry["description"], one.get("note")))),
        site=sites()[one["site"]],
        open=one["state"] == "open", reason=one.get("reason", ""), price=one["price"], options=one["options"],
        always=one.get("always", {}), items=tuple(one.get("items", ())), fields=tuple(one.get("fields", ())),
        time=one.get("time"), replies=one.get("replies"), gives=one.get("gives", {}), next=one.get("next", {}), total=one.get("total"),
        discovery=tuple(one.get("discovery", ())),
        plain=tuple(one.get("plain", ())),
    )


@cache
def left_out() -> frozenset[str]:
    """Names of reply fields that are no part of a page."""
    return frozenset(_document()["leave_out"])


@cache
def supplier() -> tuple[str, ...]:
    """The supplier's names in lower case. Nothing that a person can see holds one."""
    return tuple(_document()["supplier"])


@cache
def refusal() -> Mapping[str, Any]:
    """The fields of a reply that holds no page: whether it `worked`, its `status` and its `texts`."""
    return MappingProxyType(_document()["refusal"])


@cache
def envelope_fields() -> frozenset[str]:
    rule = refusal()
    return frozenset((rule["worked"], rule["status"], *rule["texts"], *rule.get("unavailable", ()), *rule.get("extra", ())))


@cache
def request() -> Mapping[str, str]:
    """How the supplier is asked, by the names of `page_read_spending.Supplier`."""
    return MappingProxyType(_document()["request"])


def open_options(read: Read) -> dict[str, Mapping[str, Any]]:
    options = {name: facts for name, facts in read.options.items() if "closed" not in facts and name not in read.always}
    if (count := read.next.get("count")) in options:
        # A counted continuation adds one to the current page. Both calls must accept the same shape.
        options[count] = {"minimum": 1, **options[count], "type": "integer"}
    return options


def checked(read: Read, options: Mapping[str, Any]) -> dict[str, str]:
    """Return normalized wire values or refuse before the caller reserves a read."""
    known, given, faults = open_options(read), {}, []
    for name, value in options.items():
        if name not in known:
            facts = read.options.get(name, {})
            faults.append(f"`{name}` is closed: {facts['closed']}" if "closed" in facts
                          else f"this read has no option `{name}`; it has {', '.join(known) or 'none'}")
            continue
        facts = known[name]
        text = option_value(facts, value)
        if text is None:
            faults.append(f"`{name}` takes {option_format(facts)}")
        else:
            given[name] = text
    faults += [f"`{name}` is required: {facts['text'].rstrip('.')}" for name, facts in known.items()
               if facts.get("required") and name not in options]
    if faults:
        raise ValueError(f"READ_OPTIONS: nothing was read or counted. Change this: {'; '.join(faults)}.")
    return given


def option_value(facts: Mapping[str, Any], value: Any) -> str | None:
    if type(value) not in (str, bool, int, float):
        return None
    text = str(value).lower() if isinstance(value, bool) else str(value).strip()
    kind = facts.get("type")
    values = facts.get("values")
    if not text or kind in _SHAPES and not re.fullmatch(_SHAPES[kind], text):
        return None
    if kind == "integer":
        try:
            number = int(text)
        except ValueError:
            return None
        if number < facts.get("minimum", number) or number > facts.get("maximum", number):
            return None
        text = str(number)
    if kind == "number":
        number = float(text)
        if not math.isfinite(number) or not facts.get("minimum", number) <= number <= facts.get("maximum", number):
            return None
    return text if not values or text in values else None


def option_format(facts: Mapping[str, Any]) -> str:
    if values := facts.get("values"):
        return f"one of {', '.join(values)}"
    text = {"integer": "a whole number", "number": "a number", "boolean": "true or false"}.get(
        facts.get("type"), "one text with at least one character")
    if "minimum" in facts and "maximum" in facts:
        return f"{text} from {facts['minimum']} to {facts['maximum']}"
    if "minimum" in facts:
        return f"{text} of at least {facts['minimum']}"
    if "maximum" in facts:
        return f"{text} of at most {facts['maximum']}"
    return text


@dataclass(frozen=True, slots=True)
class Failure:
    status: int
    options: tuple[str, ...]
    no_page: bool


def failure(http_status: int, reply: Mapping[str, Any], options: Sequence[str]) -> Failure | None:
    """Interpret only the supplier's envelope, irrespective of how a page is shaped."""
    rule = refusal()
    pieces = tuple(text.casefold().strip().rstrip(".!") for name in rule["texts"] for text in _said(reply.get(name)))
    texts = " ".join(pieces)
    status = reply.get(rule["status"])
    unavailable = (any(reply.get(name) is True for name in rule.get("unavailable", ()))
                   or any(piece in rule.get("unavailable_texts", ()) for piece in pieces))
    failed = (http_status != 200 or reply.get(rule["worked"]) is False or type(status) is int and status >= 400
              or any(reply.get(name) for name in rule.get("errors", ())))
    no_page = unavailable or any(form in texts for form in rule["no_page"]) and (
        failed or not any(name not in envelope_fields() and name not in left_out() for name in reply))
    if not (failed or no_page):
        return None
    effective = http_status if http_status != 200 else status if type(status) is int and status >= 400 else 400
    named = set(re.findall(r"[\w-]+", texts))
    return Failure(effective, tuple(name for name in options if name.casefold() in named), no_page)


def _said(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for member in value.values() if isinstance(value, dict) else value:
            yield from _said(member)


@cache
def media() -> frozenset[str]:
    """Names of reply fields whose links lead to a picture, a sound or a player, and to no page."""
    return frozenset(_document()["media"])


@cache
def dates() -> tuple[str, ...]:
    """Names of reply fields that show a date."""
    return tuple(_document()["dates"])


def site_of(link: str) -> Site | None:
    """The site that a link belongs to, by the hosts of this file, then by those that `link-providers` keeps together."""
    host = (urlsplit(link if "://" in link else f"https://{link}").hostname or "").lower()

    def under(hosts: Sequence[str]) -> bool:
        return any(host == suffix or host.endswith(f".{suffix}") for suffix in hosts)

    if own := next((site for site in sites().values() if under(site.hosts)), None):
        return own
    together = [row.hosts for row in link_providers.rows() if under(row.hosts)]
    kin = [site for site in sites().values() if any(set(site.hosts) & set(hosts) for hosts in together)]
    return kin[0] if len(kin) == 1 else None


def find(looking_for: str, limit: int = FOUND) -> list[Read]:
    """The open reads that fit the words, best first. A link to a known site keeps the answer to that site."""
    links = _LINK.findall(looking_for)
    site = next((found for link in links if (found := site_of(link))), None)
    asked = _words(_LINK.sub(" ", looking_for)) - set(_document().get("discovery", {}).get("ignore", ()))
    if links and not site:
        return []
    if site:
        # The fixed words of a link's path, such as the one before a number, say what kind of page it is.
        asked |= {word for link in links for part in urlsplit(link).path.split("/") if part.isalpha() for word in _words(part)}
    heads, texts, rarity = _index()
    if not site and not any(asked & head for head in heads.values()):
        return []
    scored = []
    for name, read in reads().items():
        if not read.open or site and read.site != site:
            continue
        head = asked & heads[name]
        score = sum(rarity[word] * _HEAD_WEIGHT for word in head) + sum(rarity[word] for word in (asked & texts[name]) - head)
        # Of two reads that hold the same words, the one whose name says less besides them fits better.
        score *= 1 + len(head) / len(heads[name])
        if site:
            score += "url" in read.options
        if score:
            scored.append((-score, len(scored), read))
    return [read for *_, read in sorted(scored)[:limit]]


@cache
def _index() -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, float]]:
    """The words of each open read's name and of its description, and how rare each word is among them."""
    heads, texts = {}, {}
    count: dict[str, int] = {}
    for name, read in reads().items():
        if read.open:
            heads[name] = _words(f"{name} {read.label} {read.site.label} {' '.join(read.discovery)}")
            texts[name] = _words(read.description)
            for word in heads[name] | texts[name]:
                count[word] = count.get(word, 0) + 1
    return heads, texts, {word: math.log(1 + len(heads) / number) for word, number in count.items()}


def _words(text: str) -> set[str]:
    """The words of a text. One or two letters say nothing, except where they are the name of a site."""
    found = _WORD.findall(_CASE_CHANGE.sub(" ", text).lower())
    return {_singular(word) for word in found if len(word) > 2 or word in _short_names()}


@cache
def _short_names() -> frozenset[str]:
    return frozenset(word for site in sites().values() for word in _WORD.findall(site.label.lower()) if len(word) <= 2)


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") and len(word) > 3 else word
