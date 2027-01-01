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
from .vault_store import derivation, rederive, scope_pass, sensitivity_lineage

log = logging.getLogger(__name__)

BASIS_FILE = "scope-basis"
#: Why no scope set can be judged: the policy or an input of its epoch does not read, or it moved during the audit.
MISSING, MOVED = "scope_basis_missing", "scope_basis_moved"
#: The store has yet to make the page's row anew, or to derive a page that the row comes from.
WAITS = "scope_set_waits"
_COLUMNS = ("page_scope_set.epoch", "page_scope_set.sha256", "page_scope_set.state", "page_scope_set.inherit_path",
            "page_scope_set.inherit_sha256", "scope_set.scope_ids")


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

    def page(self, path: str, body: bytes, *, is_last: bool = False) -> tuple[list[str], str | None]:
        """How the stored scope set of a page differs from the one that its bytes and the policy give, and why it cannot be
        judged. It writes nothing, so it also works on a store that is only read.

        A row that says other than Python's is a difference, also a resolved one where Python cannot tell who may read the page:
        readers take that row. Such a difference waits only while the store has yet to derive the page, or the page that the set
        comes from. An unresolved row where Python makes a resolved one waits for the scope pass, which tries it again within
        minutes: no reader takes it, and an error that went by can have left it. With ``is_last`` a row that stands for the
        present bytes and policy waits for none of that any longer. A page that Python gives no row, such as a registry of the
        vault, is right without one at once: the scope pass would make none for it either, and it can wait for long.
        """
        if self._basis is None or self.reason is not None:
            return [], self.reason or MISSING
        stored = self._conn.execute(
            "SELECT p.epoch, p.sha256, p.state, p.inherit_path, p.inherit_sha256, s.scope_ids "
            "FROM page_scope_set AS p LEFT JOIN scope_set AS s USING (scope_set_id) WHERE p.path = ?", (path,)).fetchone()
        if stored is None and self._made(path, body) is None:
            return [], None
        if self._is_owed(path):
            return [], WAITS  # no reader takes the row before the scope pass has made it anew
        made = self._made(path, body)
        if stored is not None and made is not None and stored[2] == made.state == scope_sets.UNRESOLVED:
            return [], None  # no reader takes the row, and the scope pass tries it again
        present = self._basis.epoch, hashlib.sha256(body).hexdigest()
        if stored is None or made is None:
            classes = [f"page_scope_set:{'missing' if stored is None else 'extra'}"]
        else:
            right = (*present, made.state, made.inherit_path, made.inherit_sha256,
                     None if made.scope_ids is None else scope_sets._set_id(made.scope_ids)[1])
            classes = [f"{name}:value" for name, held, due in zip(_COLUMNS, stored, right, strict=True) if held != due]
        stands = stored is not None and stored[:2] == present
        if classes and not (is_last and stands):
            if rederive.read(self._conn).state != rederive.CURRENT:
                return [], WAITS  # the facts that Python makes a row from are of an earlier release or vocabulary
            sources = {path, stored and stored[3], made and made.inherit_path} - {None}
            if derivation.pending_paths(self._conn, [*sources]) or self._has_debt(sources):
                return [], WAITS
            if stored is not None and made is not None and stored[2] == scope_sets.UNRESOLVED:
                return [], WAITS
        return classes, None

    def _has_debt(self, paths: Iterable[str]) -> bool:
        """Whether the classes of one of the pages are still to be derived. Readers take no scope set of such a page either."""
        return bool(self._basis.policy.class_scope_ids) and any(self._conn.execute(
            f"SELECT 1 FROM {sensitivity_lineage.OWED} WHERE key = ?", (path,)).fetchone() for path in paths)  # noqa: S608

    def _is_tried_again(self, path: str) -> bool:
        """Whether the page's row is unresolved. The scope pass tries each such row again, and leaves it only where Python can
        make no other."""
        row = self._conn.execute("SELECT state FROM page_scope_set WHERE path = ?", (path,)).fetchone()
        return row is not None and row[0] == scope_sets.UNRESOLVED

    def _made(self, path: str, body: bytes) -> scope_sets._Row | None:
        """The row that Python makes of the page now. A derivation that raises leaves an unresolved one, as in the store."""
        page = scope_sets.parsed_page(self._vault, path, body)
        try:
            return scope_sets._derive(self._conn, self._vault, path, body, page, self._basis)
        except (MemoryError, sqlite3.Error):
            raise  # of this process, and not of the page
        except Exception:  # noqa: BLE001 - as `scope_sets._derive_safely`
            return scope_sets._failed(path)

    def split(self, path: str, classes: Iterable[str]) -> tuple[list[str], str | None]:
        """The classes of a page's differences that can be judged, and why those of its scope set cannot."""
        classes = list(classes)
        about_scopes = [cls for cls in classes if is_of_scopes(cls)]
        reason = self.reason
        # Without a policy that could be read there is nothing to ask the rest of.
        if reason is None and about_scopes and (self._is_owed(path) or self._is_tried_again(path) or self._has_debt([path])):
            reason = WAITS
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
