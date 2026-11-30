"""Compare the refusals of different calls once each call's kept row reference is masked.

Every refused covered save keeps its own input, so two refusals of different inputs name different `exomem://queued-write/`
references. A test that proves two refusals read the same masks that one field and compares the rest.
"""

from __future__ import annotations

import json
import re
from typing import Any

from exomem import write_intake

# The reference is a fixed prefix and a hex id: a format check on a token, not a reading of meaning.
_REFERENCE = re.compile(re.escape(write_intake.REF_PREFIX) + r"[0-9a-f]+")


def without_kept_ref(payload: Any) -> Any:
    """`payload` with every kept row reference replaced by one placeholder."""
    return json.loads(_REFERENCE.sub("<kept>", json.dumps(payload)))
