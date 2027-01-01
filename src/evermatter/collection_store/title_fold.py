"""The frozen title folding rule behind a folded index key and the literal compared against it."""

import unicodedata

from .. import unicode_forms

# The persisted fold name and SQL function name are closed wire values; a changed rule is a new name.
FOLD = "title-v1"
FUNCTION = "exomem_title_fold_v1"


def title_fold_v1(text: str) -> str:
    """NFC, ``str.lower``, one space for each run of ``str.isspace()`` characters, trimmed; never casefolded.

    Stored index keys depend on this rule, so it stays self-contained: it must not follow a change to
    page-title matching (``vault.title_key``), and a different rule needs a new fold name.
    """
    # ``str.split()`` with no separator splits on exactly the ``str.isspace()`` characters and drops empty ends.
    return " ".join(unicode_forms.normalize("NFC", text).lower().split())


def unicode_version() -> str:
    """The Unicode database that folds under this interpreter; a plan records it with each folded key."""
    return unicodedata.unidata_version
