"""The release of a snapshot read whose release policy or Access rules the bounded check cannot prove (design D4).

Such a read decides under the whole policy and the whole Access file, as the store thread would, and its release
proves that decision in two phases. The first walks the policy files again and reads the Access file again before
the receipt, outside the release pin. The second, inside the receipt's transaction, compares only reads whose
cost never grows with the policy: the guard's state, the pending marker, the stats of the policy folders, of the
Access file and of the two registries that name the areas, and the session part of an enrolled vault.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from .. import access, layout
from ..governance import policy


@dataclass
class UnprovenRelease:
    """What one read decided under, and the reads that prove it again. A part that the bounded check proved is
    None here: its own recheck stays as it was."""

    vault_root: Path
    policy: policy.UnprovenReleasePolicy | None
    access_state: tuple | None
    access_stamp: object
    areas: tuple
    walked: bool = False
    #: The stamp of the kept copy of the Access rules, where those rules rest on it; else empty.
    kept: tuple = ()

    def walk_current(self) -> bool:
        """The first phase: whether the policy files and the Access rules are the ones decided under.

        Runs once, before the receipt and the release pin. Its walk ends at the read's deadline.
        """
        if self.walked:
            return True
        if self.policy is not None and not policy.release_walk_current(self.policy):
            return False
        if self.access_state is not None:
            kept = access.kept_stamp(self.vault_root)  # Before the rules are read, so a later change of it shows.
            if access.unbounded_policy_state(self.vault_root)[0] != self.access_state[0]:
                return False
            # A file that reads well decides alone, and its first read may write the copy itself.
            self.kept = (kept,) if access.rests_on_kept_rules(self.vault_root) else ()
        self.walked = True
        return True

    # The second phase runs inside the receipt's transaction, at a cost that the size of the policy never changes.

    def policy_current(self, session_decisions: list) -> bool:
        return policy.release_inputs_current(self.policy, session_decisions)

    def access_current(self) -> bool:
        return access.policy_file_stamp(self.vault_root) == self.access_stamp and (
            not self.kept or self.kept == (access.kept_stamp(self.vault_root),))

    def areas_current(self) -> bool:
        return layout.area_registry_stamps(self.vault_root) == self.areas


@contextmanager
def decide(vault_root: Path, who, *, policy_unproven: bool, access_state) -> Iterator[UnprovenRelease]:
    """Decide under the policy, and under ``access_state`` or, where it is None, the whole Access file.

    The fixed reads come first, so a change during the decision shows when the release reads them again.
    Raises `policy.SessionReleaseUnproven` for a session whose part no fixed value names (task 4.7).
    """
    root = Path(vault_root)
    areas = layout.area_registry_stamps(root)
    access_stamp = access.policy_file_stamp(root) if access_state is None else None
    with policy.unproven_release_policy(root, who) if policy_unproven else nullcontext() as decided:
        unbounded = access.unbounded_policy_state(root) if access_state is None else None
        yield UnprovenRelease(root, decided, unbounded, access_stamp, areas)
