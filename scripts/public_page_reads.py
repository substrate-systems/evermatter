"""Make the next `public-page-reads.yaml` from the supplier's published description.

    python scripts/public_page_reads.py DESCRIPTION.json [--file PACK.yaml] [--summary SUMMARY.md]

The description holds each read with its options and one example reply. For a read that the file already has, the
script refreshes only the supplier's own facts (label, description, options) and keeps what a review decided. A new
read, a new option and each one whose pricing inputs changed come out closed. The script opens nothing:
a person or agent changes `state` in the pull request, after checking the proposed fields against the example.

The pack supplies the aliases used to propose mappings. The price comparison uses the original inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import yaml

PACK = Path(__file__).resolve().parents[1] / "src/evermatter/vocabulary/packs/core/public-page-reads.yaml"
NOT_REVIEWED = "not reviewed yet"
PRICE_CHANGED = "its published terms changed and the price needs review"
ORDER = ("site", "state", "reason", "price", "amounts", "price_inputs", "options", "always", "items", "fields",
         "time", "plain", "replies", "gives", "next", "total", "discovery", "note", "example_fields")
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
# `generator`: input spellings, option aliases and proposal rules. They never decide whether two prices match.
# `discovery`: common words that add no evidence about which page to read.
# An entry's key is the supplier's name for the read. Its attributes:
#   state, reason  `open` or `closed`, and for a closed read why, in words that follow "This read is closed: ".
#   price          the most credits that one read costs without its closed options.
#   amounts        amounts and rates extracted for review.
#   price_inputs   digests of the original read and option inputs. A changed digest closes that read or option.
#   options        `required`, `type`, allowed `values` or numeric bounds, and `closed` when nobody may use it.
#   always         options that every request sends.
#   items          where the reply holds its list. A path passes through a list to each of its members. Several paths
#                  make one list.
#   fields         what the list view shows of an item, its text first. Paths start at the item.
#   time           the field of an item that says when it is said, for the lines of a transcript. They are shown in
#                  stretches of about half a minute, each with the time of its start in brackets.
#   plain          paths of untimed copies of those lines, omitted when the timed text matches.
#   replies        where an item holds the replies to it. They show the same `fields`, so a reply's own text is one.
#   gives          a field of an item, or of the reply outside the list, that fills an option of other reads:
#                  of `reads`, or without it of every read of the site that has the option.
#   next           how the next page is asked for: `take` fills options from fields of the reply, `count` names an
#                  option whose number goes up by one. There is no next page when a field of `take` is empty, `while`
#                  is false or `until` is true. `drop` names options that the next request leaves out.
#   total          where the reply says how many items there are in all.
#   discovery      words that people use to look for this read. `note` explains any limit that matters when choosing it.
#   example_fields digest of the example's unmapped paths. The proposal shows the paths when this changes.
"""

# --- Inputs for the proposal ------------------------------------------------------------------------------------- #

_EXAMPLE_LINK = re.compile(r"[,(]*\s*(?:e\.g\.|for example|such as|like so:)[^,()]*https?://[^\s,)]+\)?(?: for [A-Z][^.]*)?")
_SENTENCE = re.compile(r"(?<=[.!?:])\s+")


@cache
def _reference() -> dict:
    return yaml.safe_load(PACK.read_text(encoding="utf-8"))


class Rules:
    """The pack's spellings for proposing mappings and scrubbing descriptions."""

    def __init__(self, pack: Mapping) -> None:
        self.data = pack.get("generator", _reference()["generator"])
        self.fields = {key: re.compile(value, re.I) for key, value in self.data["fields"].items()}
        self.amounts = re.compile(self.data["amounts"], re.I)
        self.rates = re.compile(self.data["rates"], re.I)
        self.price_words = re.compile(self.data["price_words"], re.I)
        names = pack.get("supplier", _reference()["supplier"])
        host = urlsplit(pack.get("request", _reference()["request"])["origin"]).hostname
        own = "|".join(re.escape(name) for name in (*names, host) if name)
        self.supplier = re.compile(own or r"(?!)", re.I)
        self.not_shown = re.compile(own + "|" + self.data["private_words"] if own else self.data["private_words"], re.I)
        self.plain = [(re.compile(pattern), replacement) for pattern, replacement in self.data["plain_words"]]
        refusal = pack.get("refusal", _reference()["refusal"])
        self.known_fields = frozenset((
            *pack.get("leave_out", _reference()["leave_out"]), *pack.get("media", _reference()["media"]),
            *pack.get("dates", _reference()["dates"]), refusal["status"], refusal["worked"], *refusal["texts"],
            *refusal.get("unavailable", ()), *refusal.get("extra", ()),
        ))


def amounts(text: str, rules: Rules) -> list[int | str]:
    """Numbers and rates for the reviewer. A digest makes the closure decision."""
    numbers = rules.data["numbers"]
    found = {numbers[word.lower()] if word.lower() in numbers else int(word.replace(",", ""))
             for word in rules.amounts.findall(text)}
    rates = {f"per {unit.lower()}" for unit in rules.rates.findall(text)}
    return [*sorted(number for number in found if number > 1), *sorted(rates)]


def shorten(text: str, limit: int, rules: Rules) -> str:
    """Descriptions for callers omit examples and supplier account terms."""
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.DOTALL)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text).replace("**", "")
    text = _EXAMPLE_LINK.sub("", text)
    text = re.sub(r"\s*\((?:[^()]|\([^()]*\))*\bcredits?\b(?:[^()]|\([^()]*\))*\)", "", text)
    out = ""
    for sentence in _SENTENCE.split(" ".join(text.split())):
        if rules.price_words.search(sentence) or rules.not_shown.search(sentence):
            continue
        if out and len(out) + len(sentence) >= limit:
            break
        out = f"{out} {sentence}".strip()
    for pattern, plain in rules.plain:
        out = pattern.sub(plain, out)
    return out if len(out) <= limit else out[:limit].rsplit(" ", 1)[0] + " ..."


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


def _pick(found: Mapping[tuple[str, ...], int], limit: int, rules: Rules) -> list[tuple[str, ...]]:
    return sorted(found, key=lambda path: (len(path) - sum(bool(rules.fields["whose"].match(p)) for p in path[:-1]) / 2, -found[path]))[:limit]


def fields(members: list[dict], rules: Rules) -> list[str]:
    """The text, author, date, counts and link of an item, best guess first."""
    kinds: dict[str, dict[tuple[str, ...], int]] = {kind: {} for kind in ("text", "who", "when", "count", "link")}
    for member in members[:10]:
        for path, value in leaves(member):
            key, text = path[-1], isinstance(value, str)
            if any(rules.fields["beside"].search(part) for part in path[:-1]):
                continue
            is_link = text and value.startswith("http")
            person = any(rules.fields["whose"].match(part) for part in path[:-1])
            kind = ("link" if is_link and rules.fields["link"].match(key) and not person
                    else None if is_link
                    else "who" if text and (rules.fields["who"].match(key) or person and norm(key) in rules.data["person_fields"])
                    else "text" if text and rules.fields["text"].match(key) and not person
                    else "when" if rules.fields["when"].match(key) and not person
                    else "count" if rules.fields["count"].search(key) and not isinstance(value, bool) and not person
                    else None)
            if kind:
                kinds[kind][path] = kinds[kind].get(path, 0) + 1
    chosen = [path for kind, limit in (("text", 2), ("who", 2), ("when", 1), ("count", 4), ("link", 1))
              for path in _pick(kinds[kind], limit, rules)]
    return [".".join(path) for path in chosen]


def item_lists(name: str, summary: str, paged: bool, example: Any, rules: Rules) -> list[tuple[tuple[str, ...], list[dict]]]:
    """The lists that are the point of the read, or none when it is about one thing."""
    found = sorted((one for one in lists(example) if not rules.fields["apart"].search(one[0][-1])), key=lambda one: -len(json.dumps(one[1])))
    about = words(name.rsplit("/", 1)[-1] + " " + summary)
    named = [one for one in found if words(one[0][-1]) & about]
    if not named and not paged and not any(word in name for word in rules.data["list_words"]):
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
        inner = [one for one in lists(members[0]) if rules.data["time_word"] in words(one[0][-1])]
        nodes = [key for key, value in members[0].items() if isinstance(value, dict)]
        if inner:
            out.append(((*path, *inner[0][0]), inner[0][1]))
        elif len(members[0]) <= 2 and len(nodes) == 1:
            out.append(((*path, nodes[0]), [member[nodes[0]] for member in members if isinstance(member.get(nodes[0]), dict)]))
        else:
            out.append((path, members))
    return out


def replies(member: dict, rules: Rules) -> str | None:
    for key, value in member.items():
        if rules.fields["replies"].match(key):
            if isinstance(value, list):
                return key
            if isinstance(value, dict):
                inner = [name for name, one in value.items() if isinstance(one, list)]
                if inner:
                    return f"{key}.{inner[0]}"
    return None


# --- One read ---------------------------------------------------------------------------------------------------- #


def parameters(operation: Mapping, rules: Rules) -> dict[str, Mapping]:
    return {one["name"]: one for one in operation.get("parameters", []) if one.get("in") == "query" and one["name"] not in rules.data["hidden_options"]}


def example_reply(operation: Mapping) -> Any:
    content = operation.get("responses", {}).get("200", {}).get("content", {}).get("application/json", {})
    return content.get("example", {})


def option(parameter: Mapping, rules: Rules) -> dict[str, Any]:
    schema, text = parameter.get("schema", {}), parameter.get("description", "")
    out: dict[str, Any] = {"text": shorten(text, 160, rules)}
    if parameter.get("required"):
        out["required"] = True
    if schema.get("type") not in (None, "string"):
        out["type"] = schema["type"]
    if schema.get("enum"):
        out["values"] = [str(value) for value in schema["enum"]]
    for bound in ("minimum", "maximum"):
        if bound in schema:
            out[bound] = schema[bound]
    if found := amounts(text, rules):
        out["amounts"] = found
    return out


def price(operation: Mapping, rules: Rules) -> int:
    """The highest price that the text names. A review lowers it when only a closed option costs that much."""
    return max((amount for amount in amounts(f"{operation.get('summary', '')} {operation.get('description', '')}", rules) if isinstance(amount, int)), default=1)


def next_page(options: Mapping[str, Mapping], example: Any, rules: Rules) -> dict[str, Any] | None:
    asked = [name for name in options if rules.fields["paging"].search(name)]
    if not asked or not isinstance(example, dict):
        return None
    outside = [path for path, _ in _all_leaves(example)]
    flags = {"while": rules.fields["more"], "until": rules.fields["last"]}
    for name in asked:
        said = {norm(word) for word in re.findall(r"[`'\"]?([A-Za-z_]+)[`'\"]?", options[name].get("description", "")) if rules.fields["paging"].search(word)}
        ranked = sorted((path for path in outside if norm(path[-1]) in {norm(name), "next" + norm(name)} | said),
                        key=lambda path: (norm(path[-1]) != norm(name), len(path)))
        if not ranked and norm(name) == rules.data["count_option"]:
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


def propose(name: str, paths: Mapping[str, Mapping], rules: Rules) -> dict[str, Any]:
    """An entry for a read that nobody has reviewed."""
    operation = paths[name]["get"]
    options, example = parameters(operation, rules), example_reply(operation)
    summary = operation.get("summary", "")
    paging = next_page(options, example, rules)
    chosen = item_lists(name, summary, paging is not None, example, rules)
    out: dict[str, Any] = {"site": site(name), "state": "closed", "reason": NOT_REVIEWED, "price": price(operation, rules)}
    if chosen:
        members = [member for _, some in chosen for member in some]
        out["items"] = [".".join(path) for path, _ in chosen]
        out["fields"] = fields(members, rules)
        if inner := replies(members[0], rules):
            out["replies"] = inner
            answers = members
            for step in inner.split("."):
                answers = [one[step] for one in answers if one.get(step)]
                answers = [each for one in answers for each in (one if isinstance(one, list) else [one])]
            own = fields([one for one in answers if isinstance(one, dict)], rules)[:1]
            out["fields"][1:1] = [path for path in own if path not in out["fields"]]
    else:
        members = []
    if gives := _gives(name, paths, members, example, rules):
        out["gives"] = gives
    if paging:
        out["next"] = paging
    if chosen and isinstance(example, dict):
        totals = [key for key, value in example.items() if rules.fields["total"].match(key) and isinstance(value, int)]
        if totals:
            out["total"] = totals[0]
    return out


def _gives(name: str, paths: Mapping[str, Mapping], members: list[dict], example: Any, rules: Rules) -> dict[str, dict]:
    """Which fields of the reply fill which options of the other reads of the site."""
    wanted: dict[str, list[str]] = {}
    for other, methods in paths.items():
        if site(other) == site(name) and other != name:
            known = parameters(methods["get"], rules)
            plain = [key for key in known if not rules.fields["paging"].search(key)]
            for key, one in known.items():
                if one.get("required") or key == rules.data["handle_option"] or plain == [key]:
                    wanted.setdefault(key, []).append(other)
    where = [(path, value, False) for member in members[:10] for path, value in leaves(member)]
    where += [(path, value, True) for path, value in leaves(example)] if isinstance(example, dict) else []
    out: dict[str, dict] = {}
    for key, targets in wanted.items():
        if key in rules.data["unmapped_options"]:
            continue
        if key == rules.data["link_option"]:
            shapes = {other: link_shape(str(parameters(paths[other]["get"], rules)[key].get("example", ""))) for other in targets}
            best: dict[tuple[str, ...], list[str]] = {}
            for path, value, _ in where:
                if isinstance(value, str) and value.startswith("http") and (shape := link_shape(value)):
                    fits = [other for other, one in shapes.items() if one == shape]
                    if fits and path not in best:
                        best[path] = fits
            for path in sorted(best, key=len)[:2]:
                out[".".join(path)] = {"option": key, "reads": best[path]}
            continue
        paired = rules.data["paired_options"].get(key)
        ends = set(paired) if paired else {norm(key), *rules.data["option_aliases"].get(norm(key), ())}
        stem = norm(key).removesuffix("id") if norm(key).endswith("id") else None
        for path, value, _ in sorted(where, key=lambda one: (len(one[0]), one[2])):
            parent = norm(path[-2]) if len(path) > 1 else ""
            owner = rules.data["owner_aliases"].get(stem or "", (stem,))
            if (norm(path[-1]) in ends or stem and norm(path[-1]) in rules.data["owner_fields"] and parent in owner) and isinstance(value, (str, int)):
                if not any(rules.fields["beside"].search(part) for part in path):
                    out[".".join(path)] = {"option": key, **({"reads": targets} if paired else {})}
                    break
    return out


# --- The whole file ---------------------------------------------------------------------------------------------- #


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _without_examples(value: Any) -> Any:
    # Examples describe page content.
    if isinstance(value, dict):
        return {key: _without_examples(inner) for key, inner in value.items() if key not in ("example", "examples")}
    if isinstance(value, list):
        return [_without_examples(inner) for inner in value]
    return value


def price_inputs(operation: Mapping, rules: Rules) -> dict:
    options = parameters(operation, rules)
    # A default can change what an unchanged call costs, even when the caller never supplies that option.
    defaults = {key: facts["schema"]["default"] for key, facts in options.items()
                if "default" in facts.get("schema", {})}
    # What a reply looks like and how the documentation is sorted carry no price. The rest can, also a field added later.
    route = _without_examples({key: value for key, value in operation.items() if key not in ("parameters", "responses", "tags")})
    return {
        "read": _digest([route, defaults]),
        "options": {key: _digest(value) for key, value in options.items()},
    }


def _example_paths(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    if isinstance(value, dict):
        for key, inner in value.items():
            field = key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key) else "<key>"
            yield (*path, field)
            yield from _example_paths(inner, (*path, field))
    elif isinstance(value, list):
        for member in value:
            yield from _example_paths(member, path)


def unknown_paths(operation: Mapping, attributes: Mapping, rules: Rules) -> list[str]:
    """Only example field names go into a proposal, never the values in those fields."""
    paging = attributes.get("next", {})
    known = {*rules.known_fields, *attributes.get("options", {}), *attributes.get("fields", ()), *attributes.get("plain", ()),
             *attributes.get("gives", {}), *attributes.get("items", ()), *paging.get("take", {}).values(),
             paging.get("while"), paging.get("until"), attributes.get("time"), attributes.get("total"), attributes.get("replies")}
    names = {name for path in known if path for name in path.split(".")}
    names.update(alias for aliases in rules.data["option_aliases"].values() for alias in aliases)
    patterns = [value for key, value in rules.fields.items() if key not in ("apart", "beside")]
    return sorted({".".join(path) for path in _example_paths(example_reply(operation))
                   if path[-1] not in names and norm(path[-1]) not in names
                   and not any(pattern.search(path[-1]) for pattern in patterns)})


def _updated_options(name: str, operation: Mapping, reviewed: Mapping, inputs: Mapping, rules: Rules, notes: list[str]) -> dict:
    known = reviewed.get("options", {})
    prior = reviewed.get("price_inputs", {}).get("options", {})
    options = {}
    for key, parameter in parameters(operation, rules).items():
        proposed = option(parameter, rules)
        was = known.get(key)
        if was is None and reviewed:
            proposed["closed"] = NOT_REVIEWED
            notes.append(f"new option, closed: `{key}` of `{name}`")
        elif was is None:
            if "amounts" in proposed:
                proposed["closed"] = "it costs more than one read"
        else:
            proposed.update({field: was[field] for field in ("type", "minimum", "maximum", "closed", "price_note") if field in was})
            if inputs["options"][key] != prior.get(key):
                # A reviewer who sees no new price still has to see why the option was closed before.
                proposed["closed"] = "; ".join(dict.fromkeys([*was.get("closed", PRICE_CHANGED).split("; "), PRICE_CHANGED]))
                proposed.pop("price_note", None)
                notes.append(f"price input changed, closed: option `{key}` of `{name}`")
        options[key] = proposed
    notes.extend(f"option removed: `{key}` of `{name}`" for key in known if key not in options)
    return options


def next_file(description: Mapping, before: Mapping) -> tuple[dict[str, Any], list[str]]:
    """The proposed file and the changes that a reviewer needs to see."""
    rules = Rules(before)
    paths = {name: methods for name, methods in description["paths"].items() if "get" in methods}
    old, entries, notes = before.get("entries") or {}, {}, []
    sites = {key: dict(value) for key, value in (before.get("sites") or {}).items()}
    for name, methods in paths.items():
        operation = methods["get"]
        reviewed = old.get(name, {}).get("attributes", {})
        attributes = dict(reviewed) if reviewed else propose(name, paths, rules)
        inputs = price_inputs(operation, rules)
        now = amounts(f"{operation.get('summary', '')} {operation.get('description', '')}", rules)
        options = _updated_options(name, operation, reviewed, inputs, rules, notes)
        if not reviewed:
            notes.append(f"new read, closed: `{name}`")
        elif inputs["read"] != reviewed.get("price_inputs", {}).get("read"):
            attributes.update(state="closed", reason=PRICE_CHANGED, price=price(operation, rules))
            notes.append(f"price input changed, closed: `{name}`")
        elif any(key not in options or "closed" in options[key] for key in attributes.get("always", {})):
            attributes.update(state="closed", reason="a fixed option changed and is not reviewed yet")
            notes.append(f"fixed option unavailable, closed: `{name}`")
        attributes.pop("amounts", None)
        if now:
            attributes["amounts"] = now
        attributes.update(price_inputs=inputs, options=options)
        unknown = unknown_paths(operation, attributes, rules)
        attributes["example_fields"] = _digest(unknown)
        if unknown and attributes["example_fields"] != reviewed.get("example_fields"):
            notes.append(f"example fields to review in `{name}`: {', '.join(f'`{field}`' for field in unknown)}")
        tag = rules.supplier.sub("Account", (operation.get("tags") or [""])[0])
        summary = rules.supplier.sub("Account", operation.get("summary", ""))
        entries[name] = {
            "label": summary if tag.lower() in summary.lower() else f"{tag}: {summary}",
            "description": shorten(operation.get("description", ""), 280, rules),
            "attributes": {key: attributes[key] for key in ORDER if key in attributes},
        }
        if site(name) not in sites:
            links = [urlsplit(str(parameter.get("example", ""))).hostname for parameter in parameters(operation, rules).values()]
            sites[site(name)] = {"label": tag, "hosts": sorted({host.removeprefix("www.") for host in links if host})}
            notes.append(f"new site: `{site(name)}`")
    notes += [f"gone: `{name}`" for name in old if name not in paths]
    used = {site(name) for name in entries}
    ref = _reference()
    return {
        "schema_version": 1, "registry": "public-page-reads",
        **{key: before.get(key, ref[key]) for key in ("leave_out", "supplier", "refusal", "request", "media", "dates", "generator", "discovery")},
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
