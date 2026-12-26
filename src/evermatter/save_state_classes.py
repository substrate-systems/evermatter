"""State what a save with a sensitivity class takes from the vault, as `src/classes.rs` reads it.

The engine writes the classes that a caller declares, in the registry's spelling, and gives the answer that Python
words here. It never sees a scope of a policy: a vault with one is stated without any of this, so the engine gives each
save with a class back.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import sensitivity_classes
from .governance import policy


def state(vault_root: Path) -> dict[str, object] | None:
    """The classes of the registry and the answer about a page without one, or None in a vault with a policy.

    Without a policy the answer is the same for every page and every class. With one it also says what the caller may
    read of that very page, which nobody knows before the page is there. A policy that cannot be read counts as one.
    """
    if not policy.load(vault_root).empty:
        return None
    unclassified = sensitivity_classes.report(vault_root, sensitivity_classes.Classification(), rel_path=None)
    return {
        "field": sensitivity_classes.FIELD,
        "active": sorted(sensitivity_classes.active_keys(vault_root)),
        "held": sorted(sensitivity_classes.held_keys(vault_root)),
        "declared": sensitivity_classes.BASIS_DECLARED,
        # As text, because an answer keeps the order of the fields.
        "unclassified": json.dumps(unclassified, ensure_ascii=False, separators=(",", ":")),
    }
