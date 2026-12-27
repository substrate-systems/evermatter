"""Find a read of public pages, and do it, for the tool `read_public_page`.

The reviewed file (`public_page_reads`) says which reads there are, `page_read_spending` does one within its limits,
and `public_page_text` words the reply. This module checks a call before it can cost anything and keeps replies for up
to six hours, so that a kept part, item or handle needs no new read.

The kept replies are rebuildable state outside the vault, in no backup. Neither they nor the ledger leave the server.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from . import private_state, public_page_reads, public_page_text, public_page_words
from .page_read_spending import Limits, PageReader, PageReadRefused, Supplier
from .public_page_reads import Read
from .supplier_credit_ledger import CreditLedgerUnavailable

_log = logging.getLogger(__name__)

KEY_ENV = "EVERMATTER_SCRAPECREATORS_API_KEY"
#: How many reads a personal server makes in a calendar month (UTC).
ALLOWANCE_ENV = "EVERMATTER_PUBLIC_PAGE_READS_A_MONTH"
REPLIES = "public-page-replies"
SPENDING = "public-page-spending"
KEPT_SECONDS = 6 * 3600
KEPT_BYTES = 20 * 1024 * 1024
#: The most that `looking_for` takes: a long link with some words.
LOOKING_FOR_CHARS = 2_500
#: A personal server has one account.
_ACCOUNT = "personal"
_HANDLE = re.compile(r"@([0-9a-f]{6})-\d+")
_AGAIN = "Read the page again without part or item. That counts as one read."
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
    from . import acquisition_policy, cloud_artifact_transport, cloud_cell

    if cloud_cell.cloud_mode_enabled():
        if not cloud_artifact_transport.reads_pages():
            return "Reading public pages is not available here."
    elif not _key():
        return f"Reading public pages is not available here: this server has no key for it. Its owner can set one in {KEY_ENV}."
    try:
        if any(read.open and _offered(read) for read in public_page_reads.reads().values()):
            return None
    except acquisition_policy.SettingError:
        pass
    return "Reading public pages is not available here: the settings of this server turn it off."


def _key() -> str:
    return os.environ.get(KEY_ENV, "").strip()


def _allowance() -> int | None:
    given = os.environ.get(ALLOWANCE_ENV, "").strip()
    if not given:
        return None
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
    if looking_for and len(looking_for) > LOOKING_FOR_CHARS:
        raise ValueError(f"LOOKING_FOR: pass one link or a few words, in {LOOKING_FOR_CHARS:,} characters at most. Nothing was read or counted.")
    if read is None:
        if words is not None or not looking_for or part is not None or item is not None or options is not None:
            raise ValueError("READ_REQUIRED: pass looking_for with the link or a few words to find a read, or read with options to do one. words needs a read")
        return _found(looking_for)
    chosen = _chosen(read.strip())
    for label, number in (("part", part), ("item", item)):
        if number is not None and (type(number) is not int or number < 1):
            raise ValueError(f"{label.upper()}: {label} must be a whole number above 0. Nothing was read or counted.")
    if words is not None:
        if item is not None:
            raise ValueError("WORDS: pass words or item, not both. part shows more passages with the words.")
        try:
            public_page_words.Words(words)
        except ValueError as error:
            raise ValueError(f"WORDS: nothing was read or counted. {error}.") from None
    if options is not None and not isinstance(options, Mapping):
        raise ValueError("READ_OPTIONS: pass options as an object. Nothing was read or counted.")
    given = _options(vault_root, chosen, options or {})
    if part is not None or item is not None:
        kept = _kept(vault_root, chosen, given)
        if kept is None:
            raise ValueError(f"REPLY_NOT_KEPT: this reply is no longer kept. {_AGAIN}")
        usage, counted = _usage(vault_root), 0
    else:
        kept, usage, counted, refused = _obtain(vault_root, chosen, given)
        if kept is None:
            return {"outcome": "not_read", "user_summary": refused}
    try:
        page = public_page_text.render(chosen, kept.reply, given, read_at=kept.read_at, part=part or 1, item=item, words=words)
    except public_page_text.NoSuchPart as error:
        raise ValueError(f"PART_NOT_FOUND: {error}") from None
    summary = f"{chosen.label}, from the reply of {kept.read_at:%H:%M} UTC."
    used = f"You have used {usage[0]} of {usage[1]} reads this month." if usage else "The reads used this month could not be checked."
    free = " No read was counted." if not counted else ""
    return {"outcome": "read", "user_summary": f"{page.found} {summary} {used}{free}".strip(), "text": page.text}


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
                   "options": {name: _described(facts) for name, facts in public_page_reads.open_options(read).items()},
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
        from .cloud_cell import cloud_mode_enabled

        who = "operator of this service" if cloud_mode_enabled() else "owner of this server"
        raise ValueError(f"READ_CLOSED: the {who} turned {read.site.label} off.")
    return read


def _described(facts: Mapping[str, Any]) -> str:
    needed = "Required. " if facts.get("required") else ""
    allowed = f" One of: {', '.join(facts['values'])}." if facts.get("values") else ""
    return f"{needed}{facts['text'].rstrip('.')}.{allowed}"


def _options(vault_root: Path, read: Read, options: Mapping[str, Any]) -> dict[str, str]:
    known = public_page_reads.open_options(read)
    return public_page_reads.checked(read, {
        name: _value_of(vault_root, handle) if name in known and isinstance(value, str)
        and (handle := _HANDLE.fullmatch(value.strip())) else value
        for name, value in options.items()
    })


# --- A read ----------------------------------------------------------------------------------------------------------- #


def _ask(vault_root: Path, read: Read, given: Mapping[str, str]) -> dict[str, Any]:
    """Do the read here, or on Cloud in the broker, and return its `answer`."""
    from . import cloud_artifact_transport, cloud_cell

    if cloud_cell.cloud_mode_enabled():
        return cloud_artifact_transport.read_page(read.name, given)
    return answer(_own_reader(vault_root), _ACCOUNT, read, given, _OWNER_REPAIRS)


def _usage(vault_root: Path) -> tuple[int, int] | None:
    """The reads that the account used this month, and its allowance. None when neither can be known now."""
    from . import cloud_artifact_transport, cloud_cell

    if cloud_cell.cloud_mode_enabled():
        return cloud_artifact_transport.page_usage()
    try:
        return _own_reader(vault_root).usage(_ACCOUNT)
    except CreditLedgerUnavailable:
        return None


def _own_reader(vault_root: Path) -> PageReader:
    return _reader(private_state.store(vault_root, SPENDING) / "credits.sqlite", _key(), _allowance())


@lru_cache(maxsize=4)
def _reader(ledger: Path, key: str, allowance: int | None) -> PageReader:
    """One reader for each ledger, because it holds the brake. On Cloud the broker has the only one."""
    limits = Limits.personal() if allowance is None else Limits.personal(month_credits=allowance)
    return PageReader(supplier(), key, ledger, limits)


def supplier() -> Supplier:
    return Supplier(**public_page_reads.request())


def answer(
    reader: PageReader, account: str, read: Read, given: Mapping[str, str], repairs: Mapping[int, str] = MappingProxyType({}),
) -> dict[str, Any]:
    """Do one checked read. Return a page and its usage, or a refusal in the reader's own words."""
    try:
        reply = reader.read(account, read.name, {**given, **read.always}, read.price, tuple(read.options))
    except PageReadRefused as refused:
        why = repairs.get(refused.status) if refused.status is not None else None
        if why is None and refused.name != "failed":
            return {"refused": str(refused)}
        why = why or public_page_text.without_page(
            read, refused.status, no_page=refused.no_page, options=refused.options)
        suffix = "It counts as a read." if refused.counted else "No read was counted."
        return {"refused": f"{why} {suffix}"}
    return {"page": public_page_text.page_of(json.loads(reply.body)), "counted": reply.counted,
            "used": reply.used, "allowance": reply.allowance}


# --- The kept replies ------------------------------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _Kept:
    read: Read
    options: Mapping[str, str]
    reply: Mapping[str, Any]
    read_at: datetime


#: The page, what the account used of its allowance, the reads counted, and what a person is told when there is no page.
_Outcome = tuple[_Kept | None, tuple[int, int] | None, int, str]
_ACTIVE: dict[tuple[Path, str], Future[_Outcome]] = {}
_ACTIVE_LOCK = threading.Lock()


def _obtain(vault_root: Path, read: Read, options: Mapping[str, str]) -> _Outcome:
    """Share one cache lookup and dispatch with all callers already waiting for this request."""
    vault_root = vault_root.resolve()
    key = vault_root, _stem(read, options)
    with _ACTIVE_LOCK:
        active = _ACTIVE.get(key)
        if active is None:
            active = _ACTIVE[key] = Future()
            first = True
        else:
            first = False
    if not first:
        return active.result()
    try:
        if kept := _kept(vault_root, read, options):
            outcome = (kept, _usage(vault_root), 0, "")
        else:
            # A grant opens one request to the broker, so a new page brings the usage with it.
            reply = _ask(vault_root, read, options)
            outcome = ((None, None, 0, reply["refused"]) if "refused" in reply
                       else (_keep(vault_root, read, options, reply["page"]), (reply["used"], reply["allowance"]), reply["counted"], ""))
        active.set_result(outcome)
        return outcome
    except BaseException as error:
        active.set_exception(error)
        raise
    finally:
        with _ACTIVE_LOCK:
            del _ACTIVE[key]


def _stem(read: Read, options: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps([read.name, options], sort_keys=True).encode()).hexdigest()[:40]


def _keep(vault_root: Path, read: Read, options: Mapping[str, str], reply: Mapping[str, Any]) -> _Kept:
    """Keep a reply before anything else is done with it, because it is paid for. Its name ends in the mark of its handles."""
    try:
        private_state.write_record(
            private_state.store(vault_root, REPLIES), f"{_stem(read, options)}-{public_page_text.mark_of(reply)}",
            {"read": read.name, "options": options, "reply": reply}, temp_suffix=".partial")
        sweep(vault_root)
    except OSError as error:
        # The page is paid for, so it is shown. Its other parts then need a new read.
        _log.warning("the reply of a public page read could not be kept (%s)", type(error).__name__)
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
        if value := public_page_text.handles(kept.read, kept.reply, kept.options, kept.read_at).get(handle[0]):
            return value
    raise ValueError(f"HANDLE_GONE: the reply that gave {handle[0]} is no longer kept, so nothing was read or counted. "
                     "Read that page again for a new one. That counts as one read.")


def sweep(vault_root: Path) -> None:
    """Drop the replies past their time, then the oldest above the size bound."""
    private_state.trim(private_state.store(vault_root, REPLIES), seconds=KEPT_SECONDS, most_bytes=KEPT_BYTES)
