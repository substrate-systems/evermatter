"""The scopes of a page in the save audit: the policy of the audited store, for the process that judges a copy of it.

A page's stored scope set decides who may read the page. It is derived from the page and from the owner's policy, and
whether a policy compiles depends on the state root: a scope that selects a class needs a vault in store mode, and an
enrolled policy lies in the state root itself. The audit's process has a state root of its own, so it cannot compile the
policy. The service compiles it, before and after it copies the store and inside the copy's own read transaction, and
puts it beside the copy with the manifest that says that the store holds the pages.

Without that policy no scope set can be judged. The audit then names the reason and is incomplete.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import pickle
import shutil
import sqlite3
from collections.abc import Iterable, Iterator
from pathlib import Path

from . import state_migration, state_paths
from .governance import policy, scope_sets
from .vault_store import scope_pass

log = logging.getLogger(__name__)

BASIS_FILE = "scope-basis"
#: Why no scope set can be judged: the policy or an input of its epoch does not read, or it moved during the audit.
MISSING, MOVED = "scope_basis_missing", "scope_basis_moved"
#: The scope pass still owes the page a row for this policy, so its stored row is of an earlier one.
WAITS = "scope_set_waits"


# --- in the service ---------------------------------------------------------------------------


def observed(vault: Path) -> scope_sets.Basis | None:
    """What scope sets are derived with now, or None when Evermatter itself could derive none."""
    try:
        basis = scope_sets.current_basis(vault)
    except Exception:  # noqa: BLE001 - the audit goes on without the scopes and says so
        log.warning("the save audit could not read the governance policy", exc_info=True)
        return None
    return None if basis is None or basis.blocked else basis


def keep(vault: Path, copy: Path, before: scope_sets.Basis | None) -> None:
    """Put the policy that held all through the copy beside ``copy``. ``before`` is what held when the copy began."""
    after = observed(vault)
    if before is None or after is None:
        kept: scope_sets.Basis | str = MISSING
    else:
        kept = after if before.epoch == after.epoch else MOVED
    # A private folder that only the service writes, and that goes when the audit ends.
    (copy.parent / BASIS_FILE).write_bytes(pickle.dumps(kept))
    with contextlib.suppress(FileNotFoundError):
        shutil.copyfile(state_migration._manifest_path(state_paths.vault_state_dir(vault)),
                        state_migration._manifest_path(copy.parent))


# --- in the audit's process ---------------------------------------------------------------------


class Scopes:
    """What the audit's process knows of the policy, and which scope sets it can judge with that."""

    def __init__(self, conn: sqlite3.Connection, vault: Path, copy: Path) -> None:
        self._conn, self._vault = conn, vault
        self._basis: scope_sets.Basis | None = None
        #: Why no scope set can be judged, or None.
        self.reason: str | None = None
        self._is_passed = True
        if not {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}.issuperset(scope_sets.TABLES):
            return  # a store of an earlier release, which no derivation gives a scope set
        try:
            kept = pickle.loads((copy.parent / BASIS_FILE).read_bytes())
        except (OSError, pickle.UnpicklingError, EOFError):
            kept = MISSING
        if isinstance(kept, scope_sets.Basis):
            self._basis = kept
            record = scope_pass._load(conn)
            self._is_passed = (record.epoch, record.phase) == (kept.epoch, scope_pass.DONE)
        else:
            self.reason = kept

    @contextlib.contextmanager
    def deriving(self) -> Iterator[None]:
        """Let every derivation in the block read the audited store's policy, and none that this process would compile."""
        if self._basis is None:
            yield
            return
        with policy.request_policy_snapshot():
            policy._REQUEST_POLICIES.get()[str(policy.governance_root(self._vault))] = self._basis.policy
            here = observed(self._vault)
            if here is None or here.epoch != self._basis.epoch:
                # An input of the epoch that lies in the vault is another one now.
                self.reason = MOVED
            yield

    def page(self, path: str, body: bytes) -> tuple[list[str], str | None]:
        """How the stored scope set of a page differs from the one that its bytes and the policy give, and why it cannot be
        judged. It writes nothing, so it also works on a store that is only read."""
        if self._basis is None or self.reason is not None:
            return [], self.reason or MISSING
        stored = self._conn.execute(
            "SELECT p.epoch, p.state, p.sha256, p.inherit_path, p.inherit_sha256, s.scope_ids "
            "FROM page_scope_set AS p LEFT JOIN scope_set AS s USING (scope_set_id) WHERE p.path = ?", (path,)).fetchone()
        if self._is_owed(path) or (stored is not None and stored[0] != self._basis.epoch):
            return [], WAITS  # no reader takes a row of another policy, and the scope pass makes it anew
        is_unresolved = stored is not None and stored[1] == scope_sets.UNRESOLVED
        # A derivation that raises leaves such a row too.
        derive = scope_sets._derive_safely if is_unresolved else scope_sets._derive
        made = derive(self._conn, self._vault, path, body, scope_sets.parsed_page(self._vault, path, body), self._basis)
        is_resolvable = made is None or made.scope_ids is not None
        if is_unresolved or not is_resolvable:
            # No reader takes an unresolved row. It is right where Python can make no other one, and else the pass tries it again.
            return [], WAITS if is_resolvable or not is_unresolved else None
        if stored is None or made is None:
            return [] if stored is made else [f"page_scope_set:{'missing' if stored is None else 'extra'}"], None
        right = hashlib.sha256(body).hexdigest(), made.inherit_path, made.inherit_sha256, scope_sets._set_id(made.scope_ids)[1]
        names = "page_scope_set.sha256", "page_scope_set.inherit_path", "page_scope_set.inherit_sha256", "scope_set.scope_ids"
        return [f"{name}:value" for name, held, due in zip(names, stored[2:], right, strict=True) if held != due], None

    def split(self, path: str, classes: Iterable[str]) -> tuple[list[str], str | None]:
        """The classes of a page's differences that can be judged, and why those of its scope set cannot."""
        classes = list(classes)
        about_scopes = [cls for cls in classes if is_of_scopes(cls)]
        reason = self.reason or (WAITS if about_scopes and self._is_owed(path) else None)
        return (classes, None) if reason is None else ([cls for cls in classes if cls not in about_scopes], reason)

    def _is_owed(self, path: str) -> bool:
        """Whether the scope pass has yet to derive the page's row: a commit queued it, or the policy is newer than the row."""
        if self._conn.execute("SELECT 1 FROM scope_set_queue WHERE path = ?", (path,)).fetchone():
            return True
        row = self._conn.execute("SELECT epoch FROM page_scope_set WHERE path = ?", (path,)).fetchone()
        return not self._is_passed and (row is None or row[0] != self._basis.epoch)


def is_of_scopes(cls: str) -> bool:
    """Whether a class of difference (`stored_rows`) is one of the tables that decide who may read a page."""
    return cls.split(":")[0].split(".")[0] in scope_sets.TABLES
