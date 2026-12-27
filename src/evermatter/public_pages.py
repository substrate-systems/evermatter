"""Find a read of public pages, and do it, for the tool `read_public_page`.

The reviewed file (`public_page_reads`) says which reads there are, `page_read_spending` does one within its limits,
and `public_page_text` words the reply. This module checks a call before it can cost anything, and keeps each reply for
six hours, so that the same question, a later part and the handles of a reply need no new read.

The kept replies are rebuildable state outside the vault, in no backup. Neither they nor the ledger leave the server.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import private_state, public_page_reads, public_page_text, public_page_words
from .page_read_spending import Limits, PageReader, PageReadRefused, Supplier
from .public_page_reads import Read

KEY_ENV = "EVERMATTER_SCRAPECREATORS_API_KEY"
#: How many reads a personal server makes in a calendar month (UTC).
ALLOWANCE_ENV = "EVERMATTER_PUBLIC_PAGE_READS_A_MONTH"
REPLIES = "public-page-replies"
SPENDING = "public-page-spending"
KEPT_SECONDS = 6 * 3600
KEPT_BYTES = 20 * 1024 * 1024
#: A personal server has one account.
_ACCOUNT = "personal"
_HANDLE = re.compile(r"@([0-9a-f]{6})-\d+")
_AGAIN = "Read the page again without part and item. That counts as one read."
#: What only the owner of a personal server can repair, by the status that the supplier gave.
_OWNER_REPAIRS = {
    401: f"Reading public pages does not work: the key in {KEY_ENV} was refused. The owner of this server has to set a valid key.",
    402: f"Reading public pages does not work: the credits of the key in {KEY_ENV} are used up. The owner of this server has to buy more.",
}


# --- Where the tool is offered ---------------------------------------------------------------------------------------- #


def available() -> bool:
    """Whether this deployment lists `read_public_page`."""
    return _why_not() is None


def _why_not() -> str | None:
    from . import acquisition_policy, cloud_cell

    if cloud_cell.cloud_mode_enabled():
        return "Reading public pages is not available here."
    if not _key():
        return f"Reading public pages is not available here: this server has no key for it. Its owner can set one in {KEY_ENV}."
    try:
        if any(read.open and _offered(read) for read in public_page_reads.reads().values()):
            return None
    except acquisition_policy.SettingError:
        pass
    return "Reading public pages is not available here: the settings of this server turn it off."


def _key() -> str:
    return os.environ.get(KEY_ENV, "").strip()


def _allowance() -> int:
    given = os.environ.get(ALLOWANCE_ENV, "").strip()
    if not given:
        return Limits.month_credits
    if not re.fullmatch(r"0*[1-9][0-9]{0,8}", given):
        raise ValueError(f"READS_SETTING: no read was made or counted, because the setting {ALLOWANCE_ENV} is not a whole number above 0 "
                         "with at most nine digits. The owner of this server has to correct it.")
    return int(given)


def _offered(read: Read) -> bool:
    """Whether the owner of this server turned the read's site down nowhere."""
    from . import acquisition_policy

    setting = acquisition_policy.load_setting()
    return not any(acquisition_policy.turned_down(host, setting) for host in read.site.hosts or ("",))


# --- The tool --------------------------------------------------------------------------------------------------------- #


def read_public_page(
    vault_root: Path, *, looking_for: str | None = None, read: str | None = None,
    options: Mapping[str, Any] | None = None, part: int | None = None, item: int | None = None,
    words: str | None = None,
) -> dict[str, Any]:
    if why := _why_not():
        raise ValueError(f"PUBLIC_PAGES_UNAVAILABLE: {why}")
    if not read:
        if words or not looking_for:
            raise ValueError("READ_REQUIRED: pass looking_for with the link or a few words to find a read, or read with options to do one. words needs a read")
        return _found(looking_for)
    chosen = _chosen(read)
    if words is not None:
        if item is not None:
            raise ValueError("WORDS: pass words or item, not both. part shows more passages with the words.")
        try:
            public_page_words.Words(words)
        except ValueError as error:
            raise ValueError(f"WORDS: nothing was read or counted. {error}.") from None
    given = _options(vault_root, chosen, options or {})
    kept = _kept(vault_root, chosen, given)
    if kept is not None:
        summary = f"{chosen.label}, from the reply of {kept.read_at:%H:%M} UTC. No read was counted."
    elif item is not None or (part or 1) != 1:
        raise ValueError(f"REPLY_NOT_KEPT: this reply is no longer kept. {_AGAIN}")
    else:
        try:
            reply = _reader(private_state.store(vault_root, SPENDING) / "credits.sqlite", _key(), _allowance()).read(
                _ACCOUNT, chosen.name, {**given, **chosen.always}, chosen.price, tuple(chosen.options))
        except PageReadRefused as refused:
            return _not_read(chosen, refused)
        document = json.loads(reply.body)
        if why := public_page_text.refused(chosen, document):
            status = document.get(public_page_reads.refusal()["status"])
            return _no_page(_OWNER_REPAIRS.get(status, why), reply.counted)
        kept = _keep(vault_root, chosen, given, document)
        summary = f"{chosen.label}, read now. " + (
            f"You have used {reply.used} of {reply.allowance} reads this month." if reply.counted else "No read was counted.")
    try:
        page = public_page_text.render(chosen, kept.reply, given, read_at=kept.read_at, part=part or 1, item=item, words=words)
    except public_page_text.NoSuchPart as error:
        raise ValueError(f"PART_NOT_FOUND: {error}") from None
    return {"outcome": "read", "user_summary": f"{page.found} {summary}".strip(), "text": page.text}


def _found(looking_for: str) -> dict[str, Any]:
    found = _fitting(looking_for)
    if not found:
        labels = sorted({read.site.label for read in public_page_reads.reads().values() if read.open and _offered(read)})
        return {"outcome": "nothing_found", "user_summary": "No read of a public page fits these words.",
                "next_step": "Name the site and what to read there, such as its comments, posts, a profile or a search. "
                             f"The sites are {', '.join(labels)}."}
    return {
        "outcome": "found", "user_summary": f"Found {len(found)} ways to read this. Nothing was read or counted yet.",
        "reads": [{"read": read.name, "returns": f"{read.label}. {read.description}".rstrip(),
                   "options": {name: _described(facts) for name, facts in _open_options(read).items()},
                   "counts_as": "one read"} for read in found],
        "next_step": "Call read_public_page with read and options of the one that fits.",
    }


def _fitting(looking_for: str) -> list[Read]:
    found = public_page_reads.find(looking_for, limit=len(public_page_reads.reads()))
    return [read for read in found if _offered(read)][:public_page_reads.FOUND]


def call_for(link: str) -> str | None:
    """The free call that finds the reads for `link`, or None where the tool is not offered or no open read fits."""
    if not available() or not _fitting(link):
        return None
    return f"read_public_page(looking_for={json.dumps(link, ensure_ascii=False)})"


# --- The checks before a read can cost anything ----------------------------------------------------------------------- #


def _chosen(name: str) -> Read:
    read = public_page_reads.reads().get(name)
    if read is None:
        near = [one.name for one in _fitting(name)[:3]]
        raise ValueError("READ_UNKNOWN: there is no such read. " + (
            f"The nearest are {', '.join(near)}." if near else "Find one with looking_for."))
    if not read.open:
        raise ValueError(f"READ_CLOSED: This read is closed: {read.reason.rstrip('.')}. Find another with looking_for.")
    if not _offered(read):
        raise ValueError(f"READ_CLOSED: the owner of this server turned {read.site.label} off.")
    return read


def _open_options(read: Read) -> dict[str, Mapping[str, Any]]:
    """The options that a caller can give. The ones that every request sends are added here, not asked for."""
    return {name: facts for name, facts in read.options.items() if "closed" not in facts and name not in read.always}


def _described(facts: Mapping[str, Any]) -> str:
    needed = "Required. " if facts.get("required") else ""
    allowed = f" One of: {', '.join(facts['values'])}." if facts.get("values") else ""
    return f"{needed}{facts['text'].rstrip('.')}.{allowed}"


def _options(vault_root: Path, read: Read, options: Mapping[str, Any]) -> dict[str, str]:
    """The options as the request sends them, with each handle replaced by its value. A refusal names every fault."""
    known, given, faults = _open_options(read), {}, []
    for name, value in options.items():
        if value is None or value == "":
            continue
        facts = read.options.get(name)
        if name not in known:
            faults.append(f"`{name}` is closed: {facts['closed']}" if facts and "closed" in facts
                          else f"this read has no option `{name}`; it has {', '.join(known) or 'none'}")
            continue
        text = str(value).lower() if isinstance(value, bool) else str(value).strip()
        if handle := _HANDLE.fullmatch(text):
            text = _value_of(vault_root, handle)
        if isinstance(value, (dict, list)) or not _fits(facts, text):
            faults.append(f"`{name}` takes {_taken(facts)}")
        given[name] = text
    faults += [f"`{name}` is required: {facts['text'].rstrip('.')}" for name, facts in known.items()
               if facts.get("required") and name not in given]
    if faults:
        raise ValueError(f"READ_OPTIONS: nothing was read or counted. Change this: {'; '.join(faults)}.")
    return given


_SHAPES = {"integer": r"-?\d+", "number": r"-?\d+(\.\d+)?", "boolean": "true|false"}


def _fits(facts: Mapping[str, Any], text: str) -> bool:
    if values := facts.get("values"):
        return text in values
    return re.fullmatch(_SHAPES.get(facts.get("type", ""), r"(?s).*"), text) is not None


def _taken(facts: Mapping[str, Any]) -> str:
    if values := facts.get("values"):
        return f"one of {', '.join(values)}"
    return {"integer": "a whole number", "number": "a number", "boolean": "true or false"}.get(facts.get("type", ""), "one text")


# --- A read ----------------------------------------------------------------------------------------------------------- #


@lru_cache(maxsize=4)
def _reader(ledger: Path, key: str, allowance: int) -> PageReader:
    """One reader for each ledger, because it holds the brake. On Cloud the broker's reader takes this place."""
    supplier = Supplier(**public_page_reads.request(), says_no_page=public_page_reads.says_no_page)
    return PageReader(supplier, key, ledger, Limits.personal(month_credits=allowance))


def _not_read(read: Read, refused: PageReadRefused) -> dict[str, Any]:
    if refused.name == "failed":
        return _no_page(public_page_text.without_page(
            read, refused.status, no_page=refused.no_page, options=refused.options), refused.counted)
    if refused.status in _OWNER_REPAIRS:
        return _no_page(_OWNER_REPAIRS[refused.status], refused.counted)
    return {"outcome": "not_read", "user_summary": str(refused)}


def _no_page(why: str, counted: int) -> dict[str, Any]:
    return {"outcome": "not_read", "user_summary": f"{why} {'It counts as a read.' if counted else 'No read was counted.'}"}


# --- The kept replies ------------------------------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _Kept:
    read: Read
    options: Mapping[str, str]
    reply: Mapping[str, Any]
    read_at: datetime


def _stem(read: Read, options: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps([read.name, options], sort_keys=True).encode()).hexdigest()[:40]


def _keep(vault_root: Path, read: Read, options: Mapping[str, str], reply: Mapping[str, Any]) -> _Kept:
    """Keep a reply before anything else is done with it, because it is paid for. Its name ends in the mark of its handles."""
    store = private_state.store(vault_root, REPLIES)
    private_state.write_record(
        store, f"{_stem(read, options)}-{public_page_text.mark_of(reply)}",
        {"read": read.name, "options": options, "reply": reply}, temp_suffix=".partial")
    sweep(vault_root)
    return _Kept(read, options, reply, datetime.now(UTC))


def _kept_files(vault_root: Path, pattern: str) -> Iterator[_Kept]:
    for path in private_state.store(vault_root, REPLIES).glob(pattern):
        try:
            at = path.stat().st_mtime
            record = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        read = public_page_reads.reads().get(record["read"])
        if read is not None and time.time() - at < KEPT_SECONDS:
            yield _Kept(read, record["options"], record["reply"], datetime.fromtimestamp(at, UTC))


def _kept(vault_root: Path, read: Read, options: Mapping[str, str]) -> _Kept | None:
    return max(_kept_files(vault_root, f"{_stem(read, options)}-*.json"), key=lambda kept: kept.read_at, default=None)


def _value_of(vault_root: Path, handle: re.Match[str]) -> str:
    for kept in _kept_files(vault_root, f"*-{handle[1]}.json"):
        page = public_page_text.render(kept.read, kept.reply, kept.options, read_at=kept.read_at)
        if handle[0] in page.handles:
            return page.handles[handle[0]]
    raise ValueError(f"HANDLE_GONE: the reply that gave {handle[0]} is no longer kept, so nothing was read or counted. "
                     "Read that page again for a new one. That counts as one read.")


def sweep(vault_root: Path) -> None:
    """Drop the replies past their time, then the oldest above the size bound."""
    private_state.trim(private_state.store(vault_root, REPLIES), seconds=KEPT_SECONDS, most_bytes=KEPT_BYTES)
