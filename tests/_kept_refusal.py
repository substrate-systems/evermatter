"""Compare the refusals of different calls once each call's kept row is masked.

Every refused covered save keeps its input as a row that names its own `exomem://queued-write/` reference, and a repeat
of the same input counts one more attempt on that row. A test that proves two refusals read the same masks those two
facts and compares the rest.
"""

from __future__ import annotations

import json
import re
from typing import Any

from evermatter import write_intake

# The reference is a fixed prefix and a hex id: a format check on a token, not a reading of meaning.
_REFERENCE = re.compile(re.escape(write_intake.REF_PREFIX) + r"[0-9a-f]+")


def _without_attempts(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _without_attempts(item) for key, item in value.items()
                if not (key == "attempts" and "kept_state" in value)}
    if isinstance(value, list):
        return [_without_attempts(item) for item in value]
    return value


def without_kept_row(payload: Any) -> Any:
    """`payload` with every kept row reference replaced by one placeholder and the row's attempt count dropped."""
    return _without_attempts(json.loads(_REFERENCE.sub("<kept>", json.dumps(payload))))
