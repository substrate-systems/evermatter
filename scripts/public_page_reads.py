"""Make the next `public-page-reads.yaml` from the supplier's published description.

    python scripts/public_page_reads.py DESCRIPTION.json [--file PACK.yaml] [--summary SUMMARY.md]

The description holds each read with its options and one example reply. For a read that the file already has, the
script refreshes only the supplier's own facts (label, description, options) and keeps what a review decided. A new
read, a new option and each one whose text names other amounts of credits come out closed. The script opens nothing:
a person or agent changes `state` in the pull request, after checking the proposed fields against the example.

The word lists below only propose. Nothing at run time reads them.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import yaml

PACK = Path(__file__).resolve().parents[1] / "src/evermatter/vocabulary/packs/core/public-page-reads.yaml"
NOT_REVIEWED = "not reviewed yet"
PRICE_CHANGED = "its price changed and is not reviewed yet"
ORDER = ("site", "state", "reason", "price", "amounts", "options", "always", "items", "fields", "time", "replies", "gives", "next", "total")
HEADER = """\
# The reads of public pages that one supplier offers, and which of them are open. scripts/public_page_reads.py writes
# this file from the supplier's published description and keeps every reviewed value; a review changes values, never
# the layout or this comment. A read or an option is open only when this file says so.
#
# `sites`: the hosts that a site's links use. A link to one of them, or to a subdomain, belongs to the site.
# `leave_out`: fields, at any depth, which are no part of a page: those of the supplier's own envelope, and a time that it
#              computes from words of the site such as "3 weeks ago". The words are shown.
# `supplier`: its names and hosts. Nothing that a person can see holds one, so every text below is free of them.
# `refusal`: the fields of a reply without a page: whether it `worked`, its `status` and its `texts`, which are never passed on.
#            `no_page`: what those texts say, in lower case, when the page is private, removed or missing.
# `request`: how the supplier is asked: its address, the header of the key, the field of a reply that states its charge, and
#            the free read of the balance with the field of its reply.
# `media`: fields, at any depth, whose links lead to a picture, a sound or a player and to no page.
# `dates`: the names of fields that show a date. A text that shows one says that it can be approximate.
# An entry's key is the supplier's name for the read. Its attributes:
#   state, reason  `open` or `closed`, and for a closed read why, in words that follow "This read is closed: ".
#   price          the most credits that one read costs without its closed options.
#   amounts        amounts above one credit that the supplier's text names, on a read or an option. Another amount
#                  in a later description closes the read or the option.
#   options        `required`, `type`, the allowed `values`, and `closed` with the reason when nobody may use it.
#   always         options that every request sends.
#   items          where the reply holds its list. A path passes through a list to each of its members. Several paths
#                  make one list.
#   fields         what the list view shows of an item, its text first. Paths start at the item.
#   time           the field of an item that says when it is said, for the lines of a transcript. They are shown in
#                  stretches of about half a minute, each with the time of its start in brackets.
#   replies        where an item holds the replies to it. They show the same `fields`, so a reply's own text is one.
#   gives          a field of an item, or of the reply outside the list, that fills an option of other reads:
#                  of `reads`, or without it of every read of the site that has the option.
#   next           how the next page is asked for: `take` fills options from fields of the reply, `count` names an
#                  option whose number goes up by one. There is no next page when a field of `take` is empty, `while`
#                  is false or `until` is true. `drop` names options that the next request leaves out.
#   total          where the reply says how many items there are in all.
"""

# --- What the supplier's text says about credits ---------------------------------------------------------------- #

_NUMBERS = {word: number for number, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())} | {"fifteen": 15, "twenty": 20}
_AMOUNT = re.compile(r"\b(\d[\d,]*|" + "|".join(_NUMBERS) + r")[\s-]+(?:(?:API|extra|more|additional)\s+)?credits?\b", re.IGNORECASE)
_RATE = re.compile(r"\bcredits?\s+(?:per|for (?:each|every))\s+(?:\w+\s+)?(minute|second|comment|item|result|reply|video)\b", re.IGNORECASE)
_PRICE_WORDS = re.compile(r"\bcredits?\b|\bcosts?\b|\bcharg|\bpaid opt|\bbill(s|ed|ing)?\b|\bfees?\b", re.IGNORECASE)
#: An example link with its lead-in. It names a real person or company, and the option's words say what it takes.
_EXAMPLE_LINK = re.compile(r"[,(]*\s*(?:e\.g\.|for example|such as|like so:)[^,()]*https?://[^\s,)]+\)?(?: for [A-Z][^.]*)?")
#: Nobody who uses the product sees the supplier: its name, its hosts, its cache or what it asks for a longer transcript.
_SUPPLIER = re.compile(r"scrape\W?creators?", re.IGNORECASE)
_NOT_SHOWN = re.compile(
    _SUPPLIER.pattern + r"|\bcach(e|ed|ing)\b|\bpaid mode\b|allow_long_transcription|\bscrap(er|ing)\b|\d{15,}|\bceil\(|\bbase \w+ price\b", re.IGNORECASE)
_PLAIN = ((re.compile(r"\bScrape(s?)\b"), r"Read\1"), (re.compile(r"\bscrape(s?)\b"), r"read\1"),
          (re.compile(r"\bendpoint(s?)\b"), r"read\1"), (re.compile(r"\bpaid AI\b"), "AI"))
#: The supplier's cache is no option for anybody: a kept reply is Evermatter's own.
_NOT_OFFERED = {"cache_max_age"}
_SENTENCE = re.compile(r"(?<=[.!?:])\s+")


def amounts(text: str) -> list[int | str]:
    """The amounts above one credit that a text names, then each rate without an upper limit, such as `per minute`."""
    found = {_NUMBERS[word.lower()] if word.lower() in _NUMBERS else int(word.replace(",", ""))
             for word in _AMOUNT.findall(text)}
    rates = {f"per {unit.lower()}" for unit in _RATE.findall(text)}
    return [*sorted(number for number in found if number > 1), *sorted(rates)]


def shorten(text: str, limit: int) -> str:
    """The leading sentences of a text without code, links, prices and what is the supplier's own."""
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.DOTALL)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text).replace("**", "")
    text = _EXAMPLE_LINK.sub("", text)
    text = re.sub(r"\s*\((?:[^()]|\([^()]*\))*\bcredits?\b(?:[^()]|\([^()]*\))*\)", "", text)
    out = ""
    for sentence in _SENTENCE.split(" ".join(text.split())):
        if _PRICE_WORDS.search(sentence) or _NOT_SHOWN.search(sentence):
            continue
        if out and len(out) + len(sentence) >= limit:
            break
        out = f"{out} {sentence}".strip()
    for pattern, plain in _PLAIN:
        out = pattern.sub(plain, out)
    return out if len(out) <= limit else out[:limit].rsplit(" ", 1)[0] + " ..."


# --- What the example reply looks like --------------------------------------------------------------------------- #

_TEXT = re.compile(r"^(title|name|headline|text|full_?text|content|body|self_?text|desc|description|caption|message|snippet|bio|biography|signature|comment|transcript|tagline|question|answer)$", re.I)
_WHO = re.compile(r"^(user_?name|unique_?id|screen_?name|handle|nick_?name|author|full_?name|display_?name|channel_?name|subreddit|artist|company|advertiser_?name|page_?name|seller|acct)$", re.I)
_WHOSE = re.compile(r"^(author|user|owner|channel|creator|artist|company|page|account|advertiser|poster|uploader|broadcaster)$", re.I)
_WHEN = re.compile(r"^(created_?at(_iso|_utc)?|created(_utc)?|published_?(at|time|date|on)?|date_?published|create_?time(_iso|_utc)?|creation_?time|taken_?at|publish_?date|publishedtimetext|time_?ago|date|timestamp|start_?time_?text|start|posted_?at|release_?date|start_?date|updated_?at|indexed_?at|pushed_?at)$", re.I)
_COUNT = re.compile(r"((like|digg|comment|repl(y|ie)|view|play|share|retweet|repost|reaction|score|favou?rite|follower|star|fork|vote|member|quote|upvote|subscriber|track|stream|save|repin|heart|rating|review)s?_?(count|total|s)?(_?int)?$)|^(ups|score|count|price|amount|formatted_?price|duration|lengthtext|status)$", re.I)
_LINK = re.compile(r"^(url|permalink|link|share_?url|web_?url|canonical_?url|post_?url|video_?url_?page|linkedinurl|html_?url|profile_?url|seo_?url)$", re.I)
_BESIDE = re.compile(r"music|sound|quoted|retweeted|related|sponsor|cover|image|preview|watch|share_?info|commerce|thumb|avatar|attach|media|entities|badge|poll|playback|icon|picture|photo|card|similar|parent", re.I)
_APART = re.compile(r"related|similar|suggested|recommended|next", re.I)
_REPLIES = re.compile(r"^(repl(y|ies)|child_?comments?|children|comments?)$", re.I)
_PAGING = re.compile(r"cursor|continuation|next_|max_id|^after$|pagination|pagetoken|^page$|min_time", re.I)
_MORE = re.compile(r"^(has_?more|has_?next_?page|more_?available)$", re.I)
_LAST = re.compile(r"^(end_?of_?pagination|is_?last_?page)$", re.I)
_TOTAL = re.compile(r"^total(_?(count|results|videos|comments|products|reviews|ads|posts|media_?count))?$|^comment_?count$", re.I)
#: Reply names that hold what an option asks for under another name. The option's own name always counts.
_OTHER_NAMES = {
    "handle": ("uniqueid", "username", "screenname", "login"), "clipid": ("musicid",), "commentid": ("cid",),
    "userid": ("uid",), "playlistid": (), "subreddit": (),
}


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def words(text: str) -> set[str]:
    return {word.removesuffix("s") for word in re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())}


def lists(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], list[dict]]]:
    """The outermost lists of objects in a reply."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if isinstance(inner, list):
                members = [member for member in inner if isinstance(member, dict)]
                if members:
                    yield (*path, key), members
            else:
                yield from lists(inner, (*path, key))


def leaves(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from leaves(inner, (*path, key))
    elif not isinstance(value, list) and value not in (None, ""):
        yield path, value


def link_shape(url: str) -> tuple | None:
    """What two links to the same kind of page share: host, fixed path words and query names."""
    parts = urlsplit(url)
    if not parts.hostname:
        return None
    host = parts.hostname.removeprefix("www.").removeprefix("m.")
    path = tuple("@" if part.startswith("@") else part if re.fullmatch(r"[a-z]{1,12}", part) else "*"
                 for part in parts.path.split("/") if part)
    return host, path, tuple(sorted(name for name, _ in parse_qsl(parts.query) if len(name) < 4))


def _pick(found: Mapping[tuple[str, ...], int], limit: int) -> list[tuple[str, ...]]:
    return sorted(found, key=lambda path: (len(path) - sum(bool(_WHOSE.match(p)) for p in path[:-1]) / 2, -found[path]))[:limit]


def fields(members: list[dict]) -> list[str]:
    """The text, author, date, counts and link of an item, best guess first."""
    kinds: dict[str, dict[tuple[str, ...], int]] = {kind: {} for kind in ("text", "who", "when", "count", "link")}
    for member in members[:10]:
        for path, value in leaves(member):
            key, text = path[-1], isinstance(value, str)
            if any(_BESIDE.search(part) for part in path[:-1]):
                continue
            is_link = text and value.startswith("http")
            person = any(_WHOSE.match(part) for part in path[:-1])
            kind = ("link" if is_link and _LINK.match(key) and not person
                    else None if is_link
                    else "who" if text and (_WHO.match(key) or person and norm(key) in ("name", "title"))
                    else "text" if text and _TEXT.match(key) and not person
                    else "when" if _WHEN.match(key) and not person
                    else "count" if _COUNT.search(key) and not isinstance(value, bool) and not person
                    else None)
            if kind:
                kinds[kind][path] = kinds[kind].get(path, 0) + 1
    chosen = [path for kind, limit in (("text", 2), ("who", 2), ("when", 1), ("count", 4), ("link", 1))
              for path in _pick(kinds[kind], limit)]
    return [".".join(path) for path in chosen]


def item_lists(name: str, summary: str, paged: bool, example: Any) -> list[tuple[tuple[str, ...], list[dict]]]:
    """The lists that are the point of the read, or none when it is about one thing."""
    found = sorted((one for one in lists(example) if not _APART.search(one[0][-1])), key=lambda one: -len(json.dumps(one[1])))
    about = words(name.rsplit("/", 1)[-1] + " " + summary)
    named = [one for one in found if words(one[0][-1]) & about]
    if not named and not paged and "search" not in name and "trending" not in name:
        return []
    chosen = (named or found)[:1]
    # The same members under other names, such as short videos beside videos, belong to the same list.
    for path, members in found:
        if chosen and path != chosen[0][0]:
            mine, theirs = set(chosen[0][1][0]), set(members[0])
            if len(mine & theirs) >= 0.7 * min(len(mine), len(theirs)) and len(mine & theirs) > 3:
                chosen.append((path, members))
    out = []
    for path, members in chosen:
        # A wrapper with one inner object or one timed list is passed through.
        inner = [one for one in lists(members[0]) if words(one[0][-1]) & {"timestamp"}]
        nodes = [key for key, value in members[0].items() if isinstance(value, dict)]
        if inner:
            out.append(((*path, *inner[0][0]), inner[0][1]))
        elif len(members[0]) <= 2 and len(nodes) == 1:
            out.append(((*path, nodes[0]), [member[nodes[0]] for member in members if isinstance(member.get(nodes[0]), dict)]))
        else:
            out.append((path, members))
    return out


def replies(member: dict) -> str | None:
    for key, value in member.items():
        if _REPLIES.match(key):
            if isinstance(value, list):
                return key
            if isinstance(value, dict):
                inner = [name for name, one in value.items() if isinstance(one, list)]
                if inner:
                    return f"{key}.{inner[0]}"
    return None


# --- One read ---------------------------------------------------------------------------------------------------- #


def parameters(operation: Mapping) -> dict[str, Mapping]:
    return {one["name"]: one for one in operation.get("parameters", []) if one.get("in") == "query" and one["name"] not in _NOT_OFFERED}


def example_reply(operation: Mapping) -> Any:
    content = operation.get("responses", {}).get("200", {}).get("content", {}).get("application/json", {})
    return content.get("example", {})


def option(parameter: Mapping) -> dict[str, Any]:
    schema, text = parameter.get("schema", {}), parameter.get("description", "")
    out: dict[str, Any] = {"text": shorten(text, 160)}
    if parameter.get("required"):
        out["required"] = True
    if schema.get("type") not in (None, "string"):
        out["type"] = schema["type"]
    if schema.get("enum"):
        out["values"] = [str(value) for value in schema["enum"]]
    if amounts(text):
        out["amounts"] = amounts(text)
    return out


def price(operation: Mapping) -> int:
    """The highest price that the text names. A review lowers it when only a closed option costs that much."""
    return max((amount for amount in amounts(operation.get("description", "")) if isinstance(amount, int)), default=1)


def next_page(options: Mapping[str, Mapping], example: Any) -> dict[str, Any] | None:
    asked = [name for name in options if _PAGING.search(name)]
    if not asked or not isinstance(example, dict):
        return None
    outside = [path for path, _ in _all_leaves(example)]
    flags = {"while": _MORE, "until": _LAST}
    for name in asked:
        said = {norm(word) for word in re.findall(r"[`'\"]?([A-Za-z_]+)[`'\"]?", options[name].get("description", "")) if _PAGING.search(word)}
        ranked = sorted((path for path in outside if norm(path[-1]) in {norm(name), "next" + norm(name)} | said),
                        key=lambda path: (norm(path[-1]) != norm(name), len(path)))
        if not ranked and norm(name) == "page":
            return {"count": name, **_flags(outside, flags)}
        if ranked:
            return {"take": {name: ".".join(ranked[0])}, **_flags(outside, flags)}
    return None


def _flags(outside: list[tuple[str, ...]], flags: Mapping[str, re.Pattern]) -> dict[str, str]:
    return {flag: ".".join(path) for flag, pattern in flags.items() for path in outside if pattern.match(path[-1])}


def _all_leaves(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every field outside lists, an empty one too: a last page shows its token as null."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from _all_leaves(inner, (*path, key))
    elif not isinstance(value, list):
        yield path, value


def site(name: str) -> str:
    return name.split("/")[2]


def propose(name: str, paths: Mapping[str, Mapping]) -> dict[str, Any]:
    """An entry for a read that nobody has reviewed."""
    operation = paths[name]["get"]
    options, example = parameters(operation), example_reply(operation)
    summary = operation.get("summary", "")
    paging = next_page(options, example)
    chosen = item_lists(name, summary, paging is not None, example)
    out: dict[str, Any] = {"site": site(name), "state": "closed", "reason": NOT_REVIEWED, "price": price(operation)}
    if chosen:
        members = [member for _, some in chosen for member in some]
        out["items"] = [".".join(path) for path, _ in chosen]
        out["fields"] = fields(members)
        if inner := replies(members[0]):
            out["replies"] = inner
            answers = members
            for step in inner.split("."):
                answers = [one[step] for one in answers if one.get(step)]
                answers = [each for one in answers for each in (one if isinstance(one, list) else [one])]
            own = fields([one for one in answers if isinstance(one, dict)])[:1]
            out["fields"][1:1] = [path for path in own if path not in out["fields"]]
    else:
        members = []
    if gives := _gives(name, paths, members, example):
        out["gives"] = gives
    if paging:
        out["next"] = paging
    if chosen and isinstance(example, dict):
        totals = [key for key, value in example.items() if _TOTAL.match(key) and isinstance(value, int)]
        if totals:
            out["total"] = totals[0]
    return out


def _gives(name: str, paths: Mapping[str, Mapping], members: list[dict], example: Any) -> dict[str, dict]:
    """Which fields of the reply fill which options of the other reads of the site."""
    wanted: dict[str, list[str]] = {}
    for other, methods in paths.items():
        if site(other) == site(name) and other != name:
            known = parameters(methods["get"])
            plain = [key for key in known if not _PAGING.search(key)]
            for key, one in known.items():
                if one.get("required") or key == "handle" or plain == [key]:
                    wanted.setdefault(key, []).append(other)
    where = [(path, value, False) for member in members[:10] for path, value in leaves(member)]
    where += [(path, value, True) for path, value in leaves(example)] if isinstance(example, dict) else []
    out: dict[str, dict] = {}
    for key, targets in wanted.items():
        if key in ("query", "hashtag", "region", "lat", "lng", "platform", "continuationToken") and key != "continuationToken":
            continue
        if key == "url":
            shapes = {other: link_shape(str(parameters(paths[other]["get"])["url"].get("example", ""))) for other in targets}
            best: dict[tuple[str, ...], list[str]] = {}
            for path, value, _ in where:
                if isinstance(value, str) and value.startswith("http") and (shape := link_shape(value)):
                    fits = [other for other, one in shapes.items() if one == shape]
                    if fits and path not in best:
                        best[path] = fits
            for path in sorted(best, key=len)[:2]:
                out[".".join(path)] = {"option": key, "reads": best[path]}
            continue
        ends = {norm(key), *_OTHER_NAMES.get(norm(key), ())}
        if key == "continuationToken":
            ends = {"repliescontinuationtoken"}
        stem = norm(key).removesuffix("id") if norm(key).endswith("id") else None
        for path, value, _ in sorted(where, key=lambda one: (len(one[0]), one[2])):
            parent = norm(path[-2]) if len(path) > 1 else ""
            owner = {"user": ("user", "author", "owner"), "channel": ("channel", "author")}.get(stem or "", (stem,))
            if (norm(path[-1]) in ends or stem and norm(path[-1]) in ("id", "pk") and parent in owner) and isinstance(value, (str, int)):
                if not any(_BESIDE.search(part) for part in path):
                    out[".".join(path)] = {"option": key, **({"reads": targets} if key == "continuationToken" else {})}
                    break
    return out


# --- The whole file ---------------------------------------------------------------------------------------------- #


def next_file(description: Mapping, before: Mapping) -> tuple[dict[str, Any], list[str]]:
    """The next file and what changed, one line each."""
    paths = {name: methods for name, methods in description["paths"].items() if "get" in methods}
    old, entries, notes = before.get("entries") or {}, {}, []
    sites = {key: dict(value) for key, value in (before.get("sites") or {}).items()}
    for name, methods in paths.items():
        operation = methods["get"]
        reviewed = old[name]["attributes"] if name in old else None
        attributes = dict(reviewed) if reviewed else propose(name, paths)
        if reviewed is None:
            notes.append(f"new read, closed: `{name}`")
        now = amounts(operation.get("description", ""))
        if reviewed is not None and now != list(reviewed.get("amounts", ())):
            attributes |= {"state": "closed", "reason": PRICE_CHANGED, "price": price(operation)}
            notes.append(f"price changed, closed: `{name}` now names {now or 'one credit'}")
        attributes.pop("amounts", None)
        if now:
            attributes["amounts"] = now
        known = (reviewed or {}).get("options", {})
        options = {}
        for key, parameter in parameters(operation).items():
            options[key] = option(parameter)
            was = known.get(key)
            if reviewed is not None and was is None:
                options[key]["closed"] = NOT_REVIEWED
                notes.append(f"new option, closed: `{key}` of `{name}`")
            elif reviewed is not None and options[key].get("amounts") != was.get("amounts"):
                options[key]["closed"] = PRICE_CHANGED
                notes.append(f"price changed, closed: option `{key}` of `{name}`")
            elif was is not None and "closed" in was:
                options[key]["closed"] = was["closed"]
            elif reviewed is None and "amounts" in options[key]:
                options[key]["closed"] = "it costs more than one read"
        attributes["options"] = options
        tag = _SUPPLIER.sub("Account", (operation.get("tags") or [""])[0])
        summary = _SUPPLIER.sub("Account", operation.get("summary", ""))
        entries[name] = {
            "label": summary if tag.lower() in summary.lower() else f"{tag}: {summary}",
            "description": shorten(operation.get("description", ""), 280),
            "attributes": {key: attributes[key] for key in ORDER if key in attributes},
        }
        if site(name) not in sites:
            links = [urlsplit(str(parameter.get("example", ""))).hostname for parameter in parameters(operation).values()]
            sites[site(name)] = {"label": tag, "hosts": sorted({host.removeprefix("www.") for host in links if host})}
            notes.append(f"new site: `{site(name)}`")
    notes += [f"gone: `{name}`" for name in old if name not in paths]
    used = {site(name) for name in entries}
    return {
        "schema_version": 1, "registry": "public-page-reads",
        "leave_out": before.get("leave_out") or ["success", "credits_remaining", "credits_charged"],
        "supplier": before.get("supplier", []), "refusal": before.get("refusal", {}),
        "request": before.get("request", {}), "media": before.get("media", []), "dates": before.get("dates", []),
        "sites": {key: value for key, value in sites.items() if key in used}, "entries": entries,
    }, notes


def without_source(document: Mapping) -> dict[str, list[str]]:
    """Each required option that no reply fills, with the reads that need it: the person has to give it."""
    entries = {name: entry["attributes"] for name, entry in document["entries"].items()}
    filled = {(other, give["option"]) for one in entries.values() for give in one.get("gives", {}).values()
              for other in give.get("reads") or [name for name, another in entries.items() if another["site"] == one["site"]]}
    out: dict[str, list[str]] = {}
    for name, one in entries.items():
        for key, facts in one["options"].items():
            if facts.get("required") and (name, key) not in filled:
                out.setdefault(key, []).append(name)
    return out


def dump(document: Mapping) -> str:
    return HEADER + yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=4000, default_flow_style=None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("description", type=Path)
    parser.add_argument("--file", type=Path, default=PACK)
    parser.add_argument("--summary", type=Path, help="write what changed here, for the pull request")
    options = parser.parse_args()
    before = yaml.safe_load(options.file.read_text(encoding="utf-8")) if options.file.exists() else {}
    document, notes = next_file(json.loads(options.description.read_text(encoding="utf-8")), before)
    options.file.write_text(dump(document), encoding="utf-8")
    lines = [f"- {note}" for note in notes] or ["- only the supplier's words changed"]
    lines += ["", "Required options that no reply fills, so the person gives them:", ""]
    lines += [f"- `{key}`: {', '.join(f'`{name}`' for name in names)}" for key, names in without_source(document).items()]
    summary = "\n".join(lines) + "\n"
    if options.summary:
        options.summary.write_text(summary, encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
