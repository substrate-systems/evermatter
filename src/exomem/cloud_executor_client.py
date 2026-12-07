"""How a cell worker retries a request to the protected executor (contain-cloud-controller-compromise D4).

The restore worker and the export worker send their projected Kubernetes credential to the same executor and
follow one contract: the executor says "try again" with 429 or 503 and a `Retry-After`, and answers every
refusal with another status that does not heal on a retry. The values live here so that both clients keep them.
"""

from __future__ import annotations

import httpx

# One attempt is bounded by `EXCHANGE_TIMEOUT`; the whole exchange by the budget and the attempt count.
EXCHANGE_TIMEOUT = 4
RETRY_BUDGET = 60.0
RETRY_DELAY = 0.5
RETRY_AFTER_CAP = 5.0
MAX_ATTEMPTS = 10
# The executor says "try again" with these two statuses (RFC 9110); its refusals do not heal on a retry.
RETRY_STATUSES = frozenset({429, 503})


def retryable(status: int) -> bool:
    """Whether the executor's answer asks the caller to try again: a closed set of HTTP status codes."""
    return status in RETRY_STATUSES


def retry_after(response: httpx.Response) -> float:
    """The executor's delay in seconds, capped; a missing or unreadable header is the ordinary retry delay."""
    try:
        return min(max(float(int(response.headers.get("retry-after", ""))), 0.0), RETRY_AFTER_CAP)
    except ValueError:
        return RETRY_DELAY
