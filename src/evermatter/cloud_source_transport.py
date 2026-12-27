"""What a Cloud cell and the platform's broker share to fetch from a connected source (`connected-sources`).

A cell sends the identifier of the person's connection, what it asks and the seconds that its refresh has left. It names
no account, no cell and no address: the broker takes the first two from Substrate's answer about the identifier, and
the third from its own shipped row. `infra/contracts/cloud-source-connection-v1.json` fixes the identifier.
"""

from __future__ import annotations

import re

#: Apart from the route for lists, so a broker from before sources answers 404 and nothing is taken for a list.
SOURCE_PATH = "/internal/sources/v1"
#: 256 random bits as base64url without padding. The identifier is the only credential of a fetch.
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{43}")
# nosemgrep: ep-word-set -- the closed wire fields of a source request.
REQUEST_FIELDS = frozenset({"provider", "connection", "ask", "after", "seconds"})
#: What a request asks: what the broker knows of the connection, the account's item count, or one page.
ASK_CONNECTION, ASK_COUNT, ASK_PAGE = "connection", "count", "page"
ASKS = (ASK_CONNECTION, ASK_COUNT, ASK_PAGE)
MAX_REQUEST_BYTES = 4 * 1024
#: The most seconds that a cell may say its refresh has left, so also the longest that a request waits for its turn.
MAX_SECONDS = 60
#: The largest lower bound of a page, in the cursor's own unit.
MAX_AFTER = 10**15
#: The longest wait that the broker names.
MAX_WAIT_SECONDS = 60 * 60
#: Ends the JSON line that starts an answer. The bytes after it are the provider's own answer, unchanged.
HEAD_END = b"\n"
