"""The fold of a field that an agent writes as one line: a recap line (`episode_capture`) and a note summary (`note`).

Both writers import it from here, so they fold the same characters and neither imports the other.
"""

from __future__ import annotations

import re

#: A run of CR, LF, tab and the Unicode line and paragraph separators, with the plain spaces
#: around it: each run folds into one space, so every word stays and only the line layout goes.
#: A closed set of characters that Unicode fixes, not a reading of what the text means.
# Try leading spaces only at the start of their run. A break can also start
# immediately after the spaces consumed by the previous match.
_FOLDED_BREAKS = re.compile("(?:(?<! )[ ]++)?[\r\n\t\u2028\u2029]++[ ]*+")


def fold_line_breaks(text: str) -> str:
    """`text` as one line: each run of line breaks and tabs becomes one space, and the ends are trimmed."""
    return _FOLDED_BREAKS.sub(" ", text).strip()
