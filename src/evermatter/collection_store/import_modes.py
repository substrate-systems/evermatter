"""The import request modes and the fields each one takes.

This module imports nothing, so the startup coverage check and the lease can read
the modes without loading the store's database libraries.
"""

from __future__ import annotations

#: Modes that write nothing. Lease and egress classify these as reads and every other mode as a mutation.
READ_ONLY_MODES = frozenset({"preview", "status"})
#: The read modes whose answer plans a later write: a read-only vault refuses them (OpenSpec name-the-serving-vault D11).
PREVIEW_MODES = frozenset({"preview"})  # nosemgrep: ep-word-set -- the request grammar fixes these modes.
#: Each mode's required and optional request fields.
MODE_FIELDS = {
    # A preview derives the format from the file when it names none, and only a preview without a collection takes
    # `title` or `natural_key`, for the collection it drafts. `draft` asks for a draft, and `after` goes on where a reply stopped.
    "preview": ({"source_ref"}, {"format", "mapping", "members", "check_sum", "title", "natural_key", "draft",
                                  "after"}),
    "start": ({"source_ref", "format", "mapping"}, {"members", "reimport"}),
    "status": ({"continuation"}, {"after"}),
    "cancel": ({"continuation"}, set()),
}
#: Every mode an import request may name; the Records tool entries must cover each one.
MODES = frozenset(MODE_FIELDS)
#: Longest source path or row path, in UTF-8 bytes, that a mapping may name.
PATH_BYTES = 256
#: Formats whose source paths are single header names, not dotted JSON paths: a header may contain a dot.
# nosemgrep: ep-word-set -- The request grammar fixes these source formats.
HEADER_FORMATS = frozenset({"csv", "markdown-table"})
