"""The advice that a saved note cites web addresses that no Source holds (`name-cited-addresses-without-a-source`).

It runs after the write has committed, holds no lock, and only reads. A reply names at most three addresses, never
one that the page had before, and one address once a day to one caller. A host whose addresses never become
Sources goes quiet. Whether an address matters is the agent's call: the service keeps no list of hosts.

The memory of what was named belongs to this process and holds digests only.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

#: The most addresses that one reply names, and the most that one save looks up.
MAX_NAMED = 3
MAX_LOOKUPS = 8
#: How long one address may be in a reply; the end of a longer one is cut.
MAX_ADDRESS_CHARS = 300
#: A larger page is not parsed. The second bound holds for text that puts no space between its words.
MAX_WORDS = 10_000
MAX_CHARS = 100_000
#: When the step stops, with what it has found.
TIME_LIMIT_SECONDS = 0.05
#: How many named addresses of one host make it quiet while none of them became a Source.
HOST_LIMIT = 3
#: The most indexed addresses of a quiet host that one save compares with the memory.
HOST_READ_LIMIT = 2_000
MEMORY_LIMIT = 2_000
MEMORY_SECONDS = 24 * 60 * 60

_GUIDANCE = (
    "No Source that you can read holds these addresses. If the person gave you the text, or you or a helper read it "
    "and this note rests on it, {keep} with save_source: its title, url and text, or the url alone to fetch the "
    "page. Otherwise ignore this."
)

_now = time.monotonic


def enabled() -> bool:
    """Whether a save looks for cited addresses at all; `off` unless the owner turns it on."""
    return os.environ.get("EVERMATTER_UNSAVED_ADDRESSES", "off").strip().casefold() == "on"


def warm() -> None:
    """Compile the address patterns, which takes longer than a save may spend on this step. Nothing while off."""
    from . import markdown_regions

    if enabled():
        markdown_regions.web_addresses("https://example.org/a and [b](https://example.org/b)")


def guidance(disposition: str | None) -> str | None:
    """What to do with the named addresses under one `proactive_capture` value; None where saving unasked is off."""
    if disposition == "silent":
        return _GUIDANCE.format(keep="keep it")
    if disposition == "advisory":
        return _GUIDANCE.format(keep="offer to keep it")
    return None


@dataclass(slots=True)
class _Named:
    host: str
    at: float
    kept: bool = False


class Memory:
    """The addresses that this process named, by caller and as digests, oldest first."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._named: OrderedDict[str, _Named] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._named)

    def _expire(self) -> None:
        oldest = self._clock() - MEMORY_SECONDS
        while self._named and next(iter(self._named.values())).at <= oldest:
            self._named.popitem(last=False)

    def holds(self, address: str) -> bool:
        with self._lock:
            self._expire()
            return address in self._named

    def of_host(self, host: str) -> dict[str, bool]:
        """The named addresses of one host, and whether each became a Source."""
        with self._lock:
            self._expire()
            return {address: named.kept for address, named in self._named.items() if named.host == host}

    def remember(self, address: str, host: str) -> None:
        with self._lock:
            self._named.pop(address, None)
            self._named[address] = _Named(host, self._clock())
            while len(self._named) > MEMORY_LIMIT:
                self._named.popitem(last=False)

    def became_source(self, address: str) -> None:
        with self._lock:
            if (named := self._named.get(address)) is not None:
                named.kept = True


_MEMORY = Memory()


def forget() -> None:
    """Drop the memory, as a restart does."""
    global _MEMORY
    _MEMORY = Memory()


def block(vault_root: Path, state: Any, *, previous: Any = None) -> dict[str, Any] | None:
    """The addresses that this write added to a compiled page and no Source holds, or None. May raise.

    `state` is the committed page and `previous` the page before the write: before an edit, or the predecessor
    of a successor page. A queued save and a write of a batch get none, because no reply carries it.
    """
    from . import capture_scopes, due_state, lexstore, write_intake

    started = _now()
    if (
        not state.structurally_compiled
        or not _adds_address(state.body, previous.body if previous is not None else "")
        or write_intake.intake_replay_running()
        or due_state.batch_active(vault_root)
    ):
        return None
    disposition = capture_scopes.value_for_page(vault_root, state.frontmatter)
    if guidance(disposition) is None:
        return None
    added = _added(state.body, previous.body if previous is not None else "")
    if not added:
        return None
    with lexstore.shared_reads(vault_root):
        named = _Search(Path(vault_root), deadline=started + TIME_LIMIT_SECONDS).unsaved(added)
    if not named:
        return None
    return {"addresses": [_shown(address) for address in named], "disposition": disposition}


def _adds_address(after: str, before: str) -> bool:
    """Whether a line that the write added can hold an address: one string search for a page that holds none."""
    if "://" not in after:
        return False
    if "://" not in before:
        return True
    had = set(before.splitlines())
    return any("://" in line and line not in had for line in after.splitlines())


def _too_long(text: str) -> bool:
    return len(text) > MAX_CHARS or len(text.split(None, MAX_WORDS)) > MAX_WORDS


def _added(after: str, before: str) -> dict[str, str]:
    """The page's new addresses that can be a page of a public site: canonical form -> as written.

    Both pages are parsed whole, because only the page shows whether a line lies in code.
    """
    from . import duplicates, markdown_regions

    if _too_long(after) or _too_long(before):
        return {}
    found: dict[str, str] = {}
    for address in markdown_regions.web_addresses(after):
        canonical = duplicates.canonical_url(address)
        if canonical is not None and _names_a_page(canonical):
            found.setdefault(canonical, address)
    if _may_hold(before, found):
        for address in markdown_regions.web_addresses(before):
            found.pop(duplicates.canonical_url(address) or "", None)
    return found


def _may_hold(before: str, found: Mapping[str, str]) -> bool:
    """Whether the old page can cite one of the addresses, so that it has to be parsed too.

    A canonical address keeps its path and query as written. Only a Markdown escape or an entity spells them
    in another way.
    """
    if "\\" in before or "&" in before:
        return bool(found)
    parts = (urlsplit(canonical) for canonical in found)
    return any(urlunsplit(("", "", part.path, part.query, "")) in before for part in parts)


def _names_a_page(canonical: str) -> bool:
    """Whether an address names a page of a public host, not a whole site and not a local host."""
    parts = urlsplit(canonical)
    if parts.path in ("", "/") and not parts.query:
        return False
    host = parts.hostname or ""
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host.rstrip(".")


def _shown(address: str) -> str:
    return address if len(address) <= MAX_ADDRESS_CHARS else f"{address[: MAX_ADDRESS_CHARS - 1]}\u2026"


class _Search:
    """One save's lookups for one caller."""

    def __init__(self, vault_root: Path, *, deadline: float) -> None:
        from .governance import raw_protection
        from .governance.principal import effective_principal

        who = effective_principal()
        self.root = vault_root
        self.deadline = deadline
        self.caller = f"{vault_root.resolve()}\0{who.audience_id}"
        # The owner's raw-protected Sources count for the owner; another caller's lookup never meets them.
        self.include_protected = raw_protection.is_owner(who)

    def digest(self, value: str) -> str:
        return hashlib.sha256(f"{self.caller}\0{value}".encode()).hexdigest()

    def saved(self, canonical: str, paths: tuple[str, ...]) -> bool:
        """Whether one of the indexed pages is a live Source that the caller may read and holds the address."""
        from . import duplicates

        if not paths:
            return False
        found, _answered = duplicates.sources_by_url(
            self.root, canonical, limit=1, include_protected=self.include_protected, candidates=paths
        )
        return found is not None

    def unsaved(self, added: Mapping[str, str]) -> list[str]:
        """Up to three of the added addresses that no Source holds, as written, and remembered as named."""
        from . import lexstore

        fresh = [canonical for canonical in added if not _MEMORY.holds(self.digest(canonical))][:MAX_LOOKUPS]
        indexed = lexstore.indexed_source_urls(self.root, fresh) if fresh else None
        if indexed is None:
            return []
        named: dict[str, str] = {}
        hosts: dict[str, int] = {}
        for canonical in fresh:
            if len(named) == MAX_NAMED or _now() >= self.deadline:
                break
            host = urlsplit(canonical).hostname or ""
            if host not in hosts:
                hosts[host] = self.room(host)
            if hosts[host] <= 0 or self.saved(canonical, indexed[canonical]):
                continue
            named[canonical] = host
            hosts[host] -= 1
        for canonical, host in named.items():
            _MEMORY.remember(self.digest(canonical), self.digest(host))
        return [added[canonical] for canonical in named]

    def room(self, host: str) -> int:
        """How many more addresses of the host a reply may name: none once three were named and none became a Source."""
        from . import lexstore

        known = _MEMORY.of_host(self.digest(host))
        if any(known.values()):
            return MAX_NAMED
        if len(known) < HOST_LIMIT:
            return HOST_LIMIT - len(known)
        urls = lexstore.host_source_urls(self.root, host, limit=HOST_READ_LIMIT) or ()
        kept = [url for url in urls if self.digest(url) in known]
        # The index also holds Sources that the caller may not read, so the lookup decides, and not this row.
        for url, paths in ((lexstore.indexed_source_urls(self.root, kept) or {}) if kept else {}).items():
            if self.saved(url, paths):
                _MEMORY.became_source(self.digest(url))
                return MAX_NAMED
        return 0
