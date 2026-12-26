"""Short download links: a random id the serving process maps to a signed download grant.

A signed grant carries its principal and artifact descriptor, so it runs to about
2,000 characters. An agent that must copy such a link token by token corrupts it,
and the download then fails. The process that serves `/download` keeps each grant
in memory under a random 128-bit id and hands out that id instead. The grant still
decides every download: an id only names it. The table lives in memory on purpose.
A grant expires within minutes, and a restart that forgets the table only means
that the agent asks for a fresh link. A process that does not serve `/download`
cannot resolve an id, so it keeps handing out the full grant.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import OrderedDict

# Bounds memory if a client mints links in a loop; the oldest links go first.
_MAX_LINKS = 4096
# The id format: 16 random bytes in URL-safe base64 (secrets.token_urlsafe), no padding.
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{22}")

_lock = threading.Lock()
_links: OrderedDict[str, tuple[str, int]] = OrderedDict()
_serving = False


def serve() -> None:
    """Mark this process as the one that serves `/download`, so its ids resolve."""
    global _serving
    _serving = True


def short_id() -> str | None:
    """Reserve a spelling without publishing a link that can displace an earlier one."""
    return secrets.token_urlsafe(16) if _serving else None


def shorten(grant: str, expires_at: int) -> str | None:
    """Return a new id for `grant`, or None when this process cannot resolve one."""
    if (link_id := short_id()) is not None:
        publish(link_id, grant, expires_at)
    return link_id


def publish(link_id: str, grant: str, expires_at: int) -> None:
    """Publish a short link once the response is ready to carry it."""
    now = int(time.time())
    with _lock:
        # Artifact grants have the same lifetime. Reap the expired prefix and let
        # expand check expiry again for grants inserted out of issuance order.
        while _links:
            oldest = next(iter(_links))
            if len(_links) < _MAX_LINKS and _links[oldest][1] > now:
                break
            del _links[oldest]
        _links[link_id] = (grant, expires_at)


def expand(presented: str) -> str | None:
    """The grant an id names, the presented value when it is not an id, or None for an unknown or expired id."""
    if not ID_PATTERN.fullmatch(presented):
        return presented
    with _lock:
        found = _links.get(presented)
        if found is None:
            return None
        if found[1] <= int(time.time()):
            del _links[presented]
            return None
        return found[0]
