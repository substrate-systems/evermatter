"""The lists of a recall in pages: a first page of each in the reply, and a `more` value that reads the next one.

A recall decides what a turn reaches and in which order; nothing here ranks or chooses. Each list of the reply shows its
first page in whole items. A list that is read to its end says how many items it has (`total`) and how many are still to
read (`remaining`). A ranked list has no true end, so it says only that more may match. Both carry `more`.

`more` holds the list, the words and keys that the recall had where the list depends on them, and a short digest of each
item shown, so it needs nothing beside it. Only where those words are too long to travel, the caller sends them again. The
digests stand behind the last dot in the order of the items, so a reader that prints fewer items, such as the prompt
hook, cuts the value to the ones it printed (`digests`).

A page compiles the same recall again with room for that one list, for whoever asks now: the value grants
nothing, so a caller sees in a page only what a recall would show it. Whoever holds the value can read the words and refs
that the recall was asked with: they are packed, not encrypted. It runs after the terminal filter of
every door (`dispatch`), on the packet that either engine or Python compiled.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import zlib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from . import activation_conventions, recall_delivery, recall_summary, working_set
from .cli_ops import OpError

RECALL = "activate_context"
#: The arguments of a recall that only this module reads. No engine and no leaf gets them.
OWN_ARGUMENTS = ("more", "limit")  # nosemgrep: ep-word-set -- this tool's own argument names.
#: The fields that a paged list carries.
TOTAL, REMAINING, MORE, MAY_MATCH = "total", "remaining", "more", "more_may_match"
#: The packet's map of every list to its `more`, for a reader that prints a part of a list.
PAGING = "paging"

_AGENDA = "agenda"
_PREFIX = "rl1."
#: Characters of one item's digest: 30 bits, in the lower-case base32 that no credential scrubber reads as a secret.
DIGEST_CHARS = 6
#: The most characters of a `more` value before its digests, and of what it holds once it is unpacked.
_MAX_BODY_CHARS = 900
_MAX_RAW_BYTES = 16_000
#: The characters that one list may take while a page of it is compiled.
PAGE_ROOM = 200_000
MAX_PAGE = 100
#: How few items the fit leaves of a list before another list goes to nothing. The skills and the rows yield later.
MIN_PAGE = 3
#: The words and keys of a recall that decide what a turn reaches. `continuity` is not one: it says what the caller
#: holds, and its token is long. A caller that sends it again with `more` gets the subjects that it carries.
_TURN_ARGUMENTS = ("turn", "conversation", "anchor", "workspace", "repository", "repositories", "trigger", "purpose")  # nosemgrep: ep-word-set -- this tool's own argument names.

#: The types of those that are no plain text.
_SHAPES: Mapping[str, type] = {"conversation": dict, "repositories": list, "native_skills": list}  # nosemgrep: ep-word-dict -- this tool's own argument names.


class _List(NamedTuple):
    """One list of the packet: the field that holds its items, and how it reads in a sentence."""

    items: str
    label: str
    #: Whether its items follow from the words of the turn.
    of_turn: bool = True
    ranked: bool = False


#: The lists in the order of the reply. `records` is not one: each of its entries says its total, and its own call reads
#: the further rows in pages.
LISTS: Mapping[str, _List] = {  # nosemgrep: ep-word-dict -- closed wire fields of the activation reply.
    "positions": _List("items", "recorded positions"),
    "standing_rules": _List("items", "rules in force"),
    "matching_lines": _List("items", "lines that match this message", ranked=True),
    _AGENDA: _List("", "dated items", of_turn=False),
    "stance": _List("items", "standing preferences", of_turn=False),
    "task_context": _List("candidates", "leads", ranked=True),
    "turn_slice": _List("items", "pages that this message reached", ranked=True),
    "map": _List("items", "map entries", of_turn=False),
    "skills": _List("items", "skills and collections", of_turn=False),
    "domain_profiles": _List("profiles", "topic profiles"),
    "domain_registers": _List("registers", "topic vocabularies"),
}
_NOT_SHOWN = re.compile(r"Not shown: (\d+)\.")

#: Said once in a reply with a list that goes on.
GUIDE = (
    "A list with `more` goes on: call <tool> with that value as `more`; if the request was very long, send the same turn and conversation too. `limit` sets the items of that page, or of every "
    "first page when it comes with a turn. The owner sets a first page for every recall with `budgets` in the vault's "
    "activation conventions, as in standing_rules_page."
)


def page_size(root: Path, name: str) -> int:
    """The items of a first page: the vault's own setting, or the shipped one."""
    size = activation_conventions.load_conventions(root).conventions.budget(f"{name}_page")
    return int(size or MAX_PAGE)


def _whole(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_PAGE:
        raise OpError("INVALID_ARGUMENT", f"{what} is a whole number from 1 to {MAX_PAGE}.",
                      f"Send {what} again with such a number, or leave it out for the usual page.")
    return value


def _identity(item: Any) -> str:
    if not isinstance(item, Mapping):
        return str(item)
    for key in ("ref", "id"):
        if item.get(key):
            return str(item[key])
    return json.dumps([item.get(key) for key in ("kind", "domain", "name", "label", "title", "text")], default=str)


def _digest(item: Any) -> str:
    raw = hashlib.sha256(_identity(item).encode("utf-8")).digest()
    return base64.b32encode(raw).decode("ascii").lower()[:DIGEST_CHARS]


def digests(more: str, shown: int) -> str:
    """The `more` value of a list of which only the first `shown` items were printed."""
    body, dot, seen = more.rpartition(".")
    return f"{body}{dot}{seen[:shown * DIGEST_CHARS]}"


def _rows(name: str, block: Any) -> list[Any]:
    """The items of a list in the order of the packet. The agenda's stand in its parts, each with the part's name."""
    if not isinstance(block, Mapping):
        return []
    if name == _AGENDA:
        from . import agenda

        return [{"part": part, **row} for part in agenda.PARTS for row in block.get(part) or () if isinstance(row, Mapping)]
    found = block.get(LISTS[name].items)
    return list(found) if isinstance(found, list) else []


def _left(name: str, block: Mapping[str, Any]) -> int:
    """How many items the packet itself left out of a list, by the block's own count."""
    if isinstance(block.get(REMAINING), int):
        return block[REMAINING]
    if name == _AGENDA:
        return int((block.get("cut") or {}).get("rows") or 0)
    if name == "map":
        told = _NOT_SHOWN.search(str(block.get("overflow") or ""))
        return int(told.group(1)) if told else 0
    omitted = block.get("omitted")
    left = len(omitted) if isinstance(omitted, list) else omitted if type(omitted) is int else 0
    if name == "matching_lines":
        from . import matching_lines

        # The block stops at so many lines of a page and of a reply, and does not count the ones behind them.
        pages = Counter(row.get("page_ref") for row in block.get("items") or ())
        full = sum(pages.values()) >= matching_lines.PER_REPLY or max(pages.values(), default=0) >= matching_lines.PER_PAGE
        left = max(left, int(full and activation_conventions.paged() != name))
    if name == "skills":
        return left + sum(len(group or ()) for group in (block.get("names") or {}).values())
    return left + len(block.get("overflow_refs") or ())


@dataclass(frozen=True)
class Pager:
    """The pages of one recall: its first page of each list, and the `more` value of each list that goes on."""

    root: Path
    arguments: Mapping[str, Any]
    #: The caller's own first page of every list, in place of the vault's.
    size: int | None = None

    @classmethod
    def of(cls, root: Path, arguments: Mapping[str, Any]) -> Pager:
        kept = {name: arguments[name] for name in _TURN_ARGUMENTS if arguments.get(name)}
        if native := arguments.get("native_skills"):
            kept["native_skills"] = list(native)
        limit = arguments.get("limit")
        return cls(root, kept, None if limit is None else _whole(limit, "limit"))

    def first(self, packet: dict[str, Any]) -> dict[str, Any]:
        """The packet with the first page of each list, and its counts on each list that goes on."""
        out = dict(packet)
        for name, spec in LISTS.items():
            block = packet.get(name)
            if not isinstance(block, Mapping) or block.get("unchanged") is True:
                continue  # The caller holds an unchanged list, and the `more` value that came with it still reads on.
            rows = _rows(name, block)
            size = len(rows) if name == _AGENDA else self.size or page_size(self.root, name)
            left = _left(name, block)
            if len(rows) > size:
                block = {**block, spec.items: rows[:size]}
                if name == "skills":
                    block = self._skills(packet, block, rows[size:])
                elif type(block.get("omitted")) is int:
                    block["omitted"] += len(rows) - size
            out[name] = self.stamped(name, block, left + max(len(rows) - size, 0))
        return out

    def _skills(self, packet: Mapping[str, Any], block: dict[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """The skills block with the rest by name, so that a caller still sees each skill that it may choose.

        Of the rest, those that share this turn's words or a page that it reached come with their own description.
        """
        from . import recall_fit, skills_context, vault_skills

        known = {(row.get("kind"), row.get("name")): dict(row) for row in rows}
        own = recall_fit._own_skills(packet, str(self.arguments.get("turn") or ""), recall_fit.own_skills_chars(self.root))  # noqa: SLF001
        held = {(item.get("kind"), item.get("name")) for item in block.get("turn_items") or ()}
        mine = [known[key] for item in own if (key := (item.get("kind"), item.get("name"))) in known and key not in held]
        if mine:
            block["turn_items"] = [*(block.get("turn_items") or ()), *mine]
        names = {kind: list(group or ()) for kind, group in (block.get("names") or {}).items()}
        room = int(activation_conventions.load_conventions(self.root).conventions.budget("skills_names_max_chars") or 0)
        for kind, name in known:
            wanted = {**names, str(kind): [*names.get(str(kind), ()), str(name)]}
            if len(vault_skills.names_text(wanted)) > room:
                block["omitted"] = int(block.get("omitted") or 0) + 1
            else:
                names = wanted
        if names:
            block |= {"names": names, "names_advice": block.get("names_advice") or skills_context._names_advice()}  # noqa: SLF001
        return block

    def stamped(self, name: str, block: Mapping[str, Any], left: int, *, rows: Sequence[Any] | None = None) -> dict[str, Any]:
        """`block` with the counts of a list that `left` items are still to read from, or as it is when it is whole.

        `rows` are the items shown, where the block holds them in another field.
        """
        told = bare(block)
        if left <= 0:
            return told
        rows = _rows(name, block) if rows is None else rows
        if LISTS[name].ranked:
            told[MAY_MATCH] = True
        else:
            told |= {TOTAL: len(rows) + left, REMAINING: left}
        told[MORE] = self._more(name, rows, len(rows) + left)
        return told

    def shorter(self, name: str, whole: Mapping[str, Any], short: dict[str, Any], dropped: int) -> dict[str, Any]:
        """The counts of a list that the fit cut by `dropped` more items."""
        return self.stamped(name, short, _left(name, whole) + dropped) if name in LISTS else short

    def every(self, packet: Mapping[str, Any]) -> dict[str, Any]:
        """The `more` and the total of every list, for a reader that prints a part of one."""
        found: dict[str, Any] = {}
        for name, spec in LISTS.items():
            block = packet.get(name)
            rows = _rows(name, block)
            total = len(rows) + _left(name, block) if isinstance(block, Mapping) else 0
            if total:
                counted = {MAY_MATCH: True} if spec.ranked else {TOTAL: total}
                found[name] = {"label": spec.label, **counted, MORE: self._more(name, rows, total)}
        return found

    def _more(self, name: str, rows: Sequence[Any], total: int) -> str:
        spec = LISTS[name]
        kept = self.arguments if spec.of_turn else {}
        if name == "skills" and "native_skills" in self.arguments:
            kept = {"native_skills": self.arguments["native_skills"]}
        elif spec.of_turn:
            kept = {key: value for key, value in kept.items() if key != "native_skills"}
        held = {"l": name, "q": kept, "t": total}
        return _spelled(held, [_digest(row) for row in rows])


def bare(block: Any) -> Any:
    """`block` without the counts and the value of its next page."""
    if not isinstance(block, Mapping):
        return block
    return {key: value for key, value in block.items() if key not in (TOTAL, REMAINING, MORE, MAY_MATCH)}


def _spelled(held: Mapping[str, Any], seen: Sequence[str]) -> str:
    """A `more` value. Words of the recall that are too long to travel in one stay out, and it says so (`w`)."""
    for content in (held, {**held, "q": {}, "w": 1}):
        raw = zlib.compress(json.dumps(content, sort_keys=True, default=str).encode("utf-8"), 9)
        body = base64.b32encode(raw).decode("ascii").rstrip("=").lower()
        if len(body) <= _MAX_BODY_CHARS:
            break
    return f"{_PREFIX}{body}.{''.join(seen)}"


@dataclass(frozen=True)
class Page:
    """One call for the next page of a list."""

    name: str
    held: Mapping[str, Any]
    seen: tuple[str, ...]
    limit: int | None = None

    @classmethod
    def of(cls, more: object, limit: object = None) -> Page:
        try:
            if not isinstance(more, str) or not more.startswith(_PREFIX):
                raise ValueError
            body, _, seen = more.removeprefix(_PREFIX).partition(".")
            if len(body) > _MAX_BODY_CHARS or len(seen) % DIGEST_CHARS:
                raise ValueError
            unpack = zlib.decompressobj()
            held = json.loads(unpack.decompress(base64.b32decode(body.upper() + "=" * (-len(body) % 8)), _MAX_RAW_BYTES))
            if not isinstance(held, dict) or not isinstance(held.get("l"), str) or held["l"] not in LISTS:
                raise ValueError
            words = held.get("q")
            if not isinstance(words, dict) or not {*words} <= {*_TURN_ARGUMENTS, "native_skills"}:
                raise ValueError
            # A caller can write a value too, so each word has the type that the tool's own argument has.
            if any(not isinstance(value, _SHAPES.get(name, str)) for name, value in words.items()):
                raise ValueError
        except (ValueError, zlib.error, binascii.Error, RecursionError):
            raise OpError(
                "INVALID_CONTINUATION", "more is not a value that a recall returned.",
                "Copy the `more` value of the list unchanged, or leave out more and send the request as turn for a new recall.",
            ) from None
        return cls(held["l"], held, tuple(seen[at:at + DIGEST_CHARS] for at in range(0, len(seen), DIGEST_CHARS)),
                   None if limit is None else _whole(limit, "limit"))

    def arguments(self, given: Mapping[str, Any]) -> dict[str, Any]:
        """The arguments of the recall that holds the list: the value's own, and who asks now."""
        from . import working_set_runtime

        now = {name: given[name] for name in ("client", "session", "purpose") if given.get(name)}  # nosemgrep: ep-word-set -- this tool's own argument names.
        if isinstance(token := given.get("continuity"), str):
            # The caller holds the first page alone, so no list may be left out as one that it holds.
            now["continuity"] = working_set_runtime.without_attestations(token, [*LISTS])
        words = self.held["q"]
        if self.held.get("w"):
            words = {name: given[name] for name in (*_TURN_ARGUMENTS, "native_skills") if given.get(name)}
            if not words:
                raise OpError("INVALID_CONTINUATION", "The request was too long to travel in more.",
                              "Call again with this more and the same turn and conversation as before.")
        return {**words, **now}

    def reply(self, root: Path, packet: Mapping[str, Any], *, max_chars: object = None) -> dict[str, Any]:
        """The next page of the list in `packet`, and nothing else."""
        from . import agenda

        spec, block = LISTS[self.name], packet.get(self.name)
        rows = _rows(self.name, block)
        if not isinstance(block, Mapping) or (not rows and self.seen):
            return self._unread(spec)
        known = {_digest(row): row for row in rows}
        rest = [row for digest, row in known.items() if digest not in set(self.seen)]
        left = _left(self.name, block)
        changed = bool(set(self.seen) - {*known}) or (not spec.ranked and len(known) + left != self.held.get("t"))
        size = self.limit or (page_size(root, self.name) if self.name != _AGENDA else agenda.MAX_ROWS)
        room = working_set.reply_size(max_chars)
        taken = rest[:size]
        while True:
            reply = self._page(block, known, taken, len(rest) - len(taken) + left, changed)
            if len(taken) < 2 or _chars(reply) <= room:
                break
            taken = taken[:len(taken) // 2]
        if taken and _chars(reply) > room:
            reply = self._page(block, known, [_cut(taken[0], room - (_chars(reply) - _chars(taken[0])))],
                               len(rest) - 1 + left, changed, whole=taken[0])
        return reply

    def _page(self, block: Mapping[str, Any], known: Mapping[str, Any], taken: Sequence[Any], left: int, changed: bool,
              *, whole: Any = None) -> dict[str, Any]:
        spec = LISTS[self.name]
        page = self._projected(block, taken)
        said = f"{len(taken)} more {spec.label}" if taken else f"No more {spec.label} to read"
        if spec.ranked:
            page[MAY_MATCH] = True
            said += "; more may match." if left else "; search_memory looks further."
        else:
            total = len(known) + _left(self.name, block)
            page |= {TOTAL: total, REMAINING: left}
            said += f"; {left} of {total} still to read." if left else f"; that is all {total}."
        if left and taken:
            shown = [*self.seen, *(_digest(row) for row in ([whole] if whole is not None else taken))]
            # Only what the list still holds: an item that left it is no mark of a place.
            kept = [digest for digest in shown if digest in known]
            page[MORE] = _spelled({**self.held, "t": len(known) + _left(self.name, block)}, kept)
        reply: dict[str, Any] = {"user_summary": said, self.name: page}
        limits = []
        if changed:
            reply["list_changed"] = True
            limits.append("The list changed after its last page, so an item before this page may be new. Recall again with "
                          "the same turn to read it from its start.")
        if left and not taken:
            limits.append("The rest of this list cannot be read in pages. Use search_memory for it.")
        if limits:
            reply["limits"] = limits
        return reply

    def _projected(self, block: Mapping[str, Any], taken: Sequence[Any]) -> dict[str, Any]:
        if self.name == _AGENDA:
            page: dict[str, Any] = {key: block[key] for key in ("day", "counts") if key in block}
            for row in taken:
                page.setdefault(row["part"], []).append({key: value for key, value in row.items() if key != "part"})
            return page
        plain = {key: value for key, value in block.items()
                 if key not in ("names", "names_advice", "turn_items", "overflow_refs", "omitted", "methods")}
        shown = recall_summary.project({self.name: {**plain, LISTS[self.name].items: list(taken)}})
        return dict(shown.get(self.name) or {})

    def _unread(self, spec: _List) -> dict[str, Any]:
        return {
            "user_summary": f"Memory could not read the {spec.label} this time.",
            "limits": [f"The {spec.label} were not read: this is no sign that there are no more. Call again with the same "
                       "more, or recall again with the same turn."],
        }


def _chars(value: Any) -> int:
    from . import recall_fit

    return recall_fit.text_chars(value)


def _cut(row: Any, room: int) -> Any:
    """One item that is longer than a whole reply, with its text cut and the call that reads it whole."""
    from . import capabilities

    if not isinstance(row, Mapping):
        return row
    longest = max((key for key, value in row.items() if isinstance(value, str)), key=lambda key: len(row[key]), default=None)
    if longest is None:
        return row
    ref = str(row.get("ref") or row.get("title") or "")
    call = capabilities.active_call_text("read_memory", {"path": ref}) if ref else "search_memory"
    note = f" [Cut here. Read it whole with {call}.]"
    return {**row, longest: row[longest][:max(room - 2 * len(note), 200)] + note}


def dispatch(invoke: Callable[..., Any], command: Any, root: Path, *injected: Any, fitted: bool = False, **arguments: Any) -> Any:
    """Invoke a command for a door. A recall with `more` gives the next page of one list.

    Another recall of a door whose reply is not `fitted` afterwards carries the `more` value of each list beside the
    packet, and its first pages where the caller asked for a size. Any other command passes through.
    """
    if getattr(command, "name", None) != RECALL:
        return invoke(command, root, *injected, **arguments)
    own = {name: arguments.pop(name, None) for name in OWN_ARGUMENTS}
    if own["more"] is not None:
        page = Page.of(own["more"], own["limit"])
        control = {name: value for name, value in arguments.items() if name not in _recall_arguments(command)}
        # A page shows one list, so nothing that the recall gives out once counts as delivered by it. The connector holds
        # its own queue for that.
        outer = recall_delivery.holding()
        with activation_conventions.paging(page.name), recall_delivery.held() if outer is None else nullcontext():
            packet = invoke(command, root, *injected, **control, **page.arguments(arguments))
        return page.reply(root, packet, max_chars=arguments.get("max_chars")) if isinstance(packet, Mapping) else packet
    pager = Pager.of(root, {**arguments, **own})
    packet = invoke(command, root, *injected, **arguments)
    if fitted or not isinstance(packet, dict) or "user_summary" not in packet:
        return packet
    if pager.size:
        packet = pager.first(packet)
    found = pager.every(packet)
    return {**packet, PAGING: found} if found else packet


def _recall_arguments(command: Any) -> frozenset[str]:
    return frozenset(param.name for param in command.params)


def guide() -> str:
    from . import capabilities

    return GUIDE.replace("<tool>", capabilities.active_spell_call(RECALL, {})[0])


def goes_on(reply: Mapping[str, Any]) -> bool:
    """Whether a list of the reply has a next page."""
    return any(isinstance(reply.get(name), Mapping) and MORE in reply[name] for name in LISTS)
