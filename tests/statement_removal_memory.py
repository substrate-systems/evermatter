"""One test memory for the statement-removal suites: files or a single store, and a scanner for words."""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from statement_scan import holds
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from evermatter import compiled_history, edit, memory_refs, note, relation_review
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.governance import egress, membership, policy
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.statement_removal import memory as stored_memory
from evermatter.statement_removal import pages
from evermatter.vault_store import derivation, projector, read

INSIGHTS = "Knowledge Base/Notes/Insights"
WORDS = "Mira swims daily"
SENTENCE = f"{WORDS} before work."
OBSERVATION = "## Observations\n\n- [operating constraint] Keep retries bounded #reliability"
OUTSIDER = RequestPrincipal(audience_id="external", surface="mcp", resolved=True)
#: The free pages of the store file have a cleaner of their own; ``_tables_holding`` reads its pages and journal as rows.
STORE_FILES = frozenset({
    "Knowledge Base/_Collections/collections.sqlite", "Knowledge Base/_Collections/collections.sqlite-wal",
})
#: What the removal of a page leaves to the cleaners of the listings and the activity log as well.
OTHER_PIECES = STORE_FILES | {
    "Knowledge Base/index.md", "Knowledge Base/Sources/index.md", "Knowledge Base/log.md",
}

stored, writer, served = read_write.stored, read_write.writer, write_path.served


class Memory:
    """A test memory and the few operations that the suites repeat."""

    def __init__(self, root: Path, writer=None) -> None:
        self.root, self.writer = root, writer

    @property
    def stored(self) -> bool:
        return self.writer is not None

    def settle(self) -> None:
        """What the service does after a write: derive the rows, then project the files."""
        if self.writer is not None:
            derivation.drain(self.root, self.writer)
            projector.Projector(self.root, run=lambda work: work(self.writer)).run_pass()

    def note(self, title: str, body: str, **fields) -> str:
        fields.setdefault("relation_disposition", "reviewed_none")
        if fields["relation_disposition"] == "reviewed_none":
            fields.setdefault("relation_review_reason", "Nothing fits yet")
        else:
            del fields["relation_disposition"]
        made = note.note(
            self.root, content=f"# {title}\n\n{body}\n\n{OBSERVATION}\n", note_type="insight", title=title,
            today=dt.date(2026, 7, 14), **fields,
        )
        self.settle()
        return made.path

    def edit(self, rel: str, old: str, new: str, **fields) -> None:
        edit.edit(
            self.root, path=rel, why=fields.pop("why", "a reworded line"), old_string=old, new_string=new,
            today=dt.date(2026, 7, 15), **fields,
        )
        self.settle()

    def put(self, rel: str, text: str) -> None:
        vault_module.batch_atomic_write([vault_module.PlannedWrite(self.root / rel, text)], vault_root=self.root)
        self.settle()

    def text(self, rel: str) -> str:
        found = stored_memory.read(self.root, rel)
        assert found is not None, rel
        return found[0]

    def there(self, rel: str) -> bool:
        return stored_memory.holds(self.root, rel)

    def whole(self, rel: str, *, shown: bool = True) -> pages.Whole:
        return pages.Whole(rel, vault_module.content_hash(self.text(rel)), shown)

    def identity(self, rel: str) -> str:
        found = memory_refs.identity_from_markdown(self.text(rel))
        assert found is not None
        return found

    def history(self, rel: str) -> list[dict]:
        """The page's kept versions that a reader gets, newest first."""
        return compiled_history.read(self.root, path=rel)["revisions"]

    def entries(self, reference: str) -> list[dict]:
        return [json.loads(compiled_history.read_entry(self.root, path=path) or "null")
                for path in stored_memory.versions(self.root, reference)]

    def reviewed(self, rel: str) -> bool:
        """Whether an earlier review decision was carried to exactly the page as it is now."""
        text = self.text(rel)
        identity = memory_refs.identity_from_markdown(text)
        slot = relation_review.load_lifecycle_prepared(self.root, identity)
        return slot is not None and slot.after_source_hash == vault_module.content_hash(text) and (
            slot.after_path == rel and slot.before_path == rel and slot.carried_from is not None
        )

    def cuts(self, rel: str, stretch: str = SENTENCE) -> list[pages.Cut]:
        """A mark for the stretch in the page and in each kept version that holds it."""
        text = self.text(rel)
        marks = [_cut(rel, text, stretch, None)] if stretch in text else []
        reference = memory_refs.ref_from_markdown(text)
        for path in stored_memory.versions(self.root, reference) if reference else ():
            entry = json.loads(compiled_history.read_entry(self.root, path=path) or "null")
            source = entry["prior"]["source"]
            if stretch in source:
                marks.append(_cut(rel, source, stretch, path.rsplit("/", 1)[-1].removesuffix(".json")))
        return marks

    def remove(self, *marks, words: tuple[str, ...] = (WORDS,), progress: pages.Progress | None = None):
        report = pages.remove(
            self.root, marks, pages.Wordings(words), progress=progress or pages.Progress(),
        )
        self.settle()
        return report

    def govern(self, path: str, *, ceiling: int = 0) -> None:
        """An access rule on ``path`` that hands an outside reader at most ``ceiling``."""
        folder = self.root / "Knowledge Base/_Governance"
        for name, text in {
            "scopes/held.yaml": "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n"
                                f'paths: ["{path}"]\n',
            "rules/held.yaml": "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
                               'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\n'
                               f"ceiling: {ceiling}\n",
        }.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        policy._CACHE.clear()
        membership.clear_memo()

    def seen_outside(self) -> set[str]:
        """Every page that the outside reader gets now."""
        # A reader is another thread of the service: the store thread serves its writer alone.
        with ThreadPoolExecutor(1) as reader:
            return reader.submit(self._shown).result()

    def _shown(self) -> set[str]:
        shows = egress.restricted_release_filter(self.root, principal=OUTSIDER)
        assert shows is not None
        return {rel for rel in stored_memory.pages(self.root) if shows(rel)}

    def holding(self, *words: str, others: frozenset[str] = OTHER_PIECES) -> list[str]:
        """Every file and store table of the memory in which one of ``words`` stands in any form, without ``others``."""
        found = []
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root).as_posix()
            if rel in others:
                continue
            if holds(rel.encode(), words) or path.is_file() and holds(path.read_bytes(), words):
                found.append(rel)
        if self.stored:
            found += self._tables_holding(words, others)
        return found

    def _tables_holding(self, words: tuple[str, ...], others: frozenset[str]) -> list[str]:
        with read.snapshot(self.root) as view:
            pages_held = [
                f"store:{page.path}" for page in view.pages()
                if page.path not in others
                and (holds(page.path.encode(), words) or holds(view.page(page.path).body, words))
            ]
        with closing(connection.open_reader(connection.store_path(self.root))) as reader:
            journal = [
                f"journal:{seq}" for seq, *held in reader.execute(
                    "SELECT seq, path, from_path, reason FROM store_audit"
                ) if any(value is not None and holds(value.encode(), words) for value in held)
            ]
        return pages_held + journal


def _cut(rel: str, text: str, stretch: str, version: str | None) -> pages.Cut:
    at = text.index(stretch)
    end = at + len(stretch)
    return pages.Cut(rel, stretch, text[max(0, at - 12) : at], text[end : end + 12], version)


@pytest.fixture(params=["files", "store"])
def memory(request):
    if request.param == "store":
        found = Memory(request.getfixturevalue("served"), request.getfixturevalue("writer"))
    else:
        found = Memory(request.getfixturevalue("vault"))
    with request_scope(owner_principal(surface="mcp")):
        yield found
