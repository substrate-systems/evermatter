"""Each registered read answers a filtering caller as if its withheld pages were absent, and names none of them.

OpenSpec join-page-visibility-in-the-store, task 2.7: the equality check and the canary run of the parity proof.
Each registered read runs in store mode as the external caller on the read-surface vault, whose policy withholds
pages from that caller, one of them a homonym of a visible page. The canary run fails when the answer names a
withheld page's path or a title that only a withheld page holds. The equality check then deletes the withheld
pages and asks again: the answer must not change, so no count, rank or resolution moved with them.
"""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import migrate_apply, vault  # noqa: F401
from test_vault_store_read_surface import (
    READ_INVOCATIONS,
    SAMPLES,
    answer,
    clear_reader_caches,
    comparable,
    prepare_sample,
    validation_clock,  # noqa: F401
)
from test_vault_store_readers import EXTERNAL

from exomem.collection_store import connection
from exomem.collection_store.writer import CollectionWriter
from exomem.governance.principal import request_scope
from exomem.vault_store import derivation, read, rederive, write

pytestmark = pytest.mark.timeout(400)

#: The fields of a registered read's answer that legitimately change when the withheld pages go, and why. An entry
#: names a deliberate difference of the design or an exception that the read's contract states; nothing else belongs
#: here. Each named field must still be present in the answer, so an entry cannot outlive its field.
COMMIT_COUNTER = "the store revision counts commits, and deleting the withheld pages is one"
DIFFERENCES: dict[str, tuple[tuple[tuple[str, ...], ...], str]] = {
    "coordination_status": ((("vault_store", "revision"),), COMMIT_COUNTER),
    "viewer_map": ((("snapshot", "generation"),), COMMIT_COUNTER),
}


def without(answer, fields):
    """`answer` with each named field removed; a named field that is missing fails, so the entry is stale."""
    trimmed = json.loads(json.dumps(answer))
    for field in fields:
        parent = trimmed
        for key in field[:-1]:
            parent = parent[key]
        assert field[-1] in parent, f"{'.'.join(field)} is no longer in the answer; remove its DIFFERENCES entry"
        del parent[field[-1]]
    return trimmed


def withheld_pages(root):
    """The stored pages that the external caller may not know by name, with each page's title."""
    with request_scope(EXTERNAL), read.request_snapshot(root), read.snapshot(root) as snapshot:
        named = {path for (path,) in snapshot.governed().execute("SELECT path FROM named_pages")}
        rows = snapshot.connection.execute(
            "SELECT path, json_extract(frontmatter_json, '$.title') FROM "
            f"{snapshot._trusted('store_pages_meta')}"  # noqa: SLF001 - the test reads every page whole
        ).fetchall()
    return {path: title for path, title in rows if path not in named}, {
        title for path, title in rows if path in named and title
    }


def canaries(root):
    """What an external answer must never contain: each withheld path, in vault and Knowledge Base form, and each
    title that only withheld pages hold. A withheld homonym's title names a visible page too, so it is no canary."""
    withheld, visible_titles = withheld_pages(root)
    found = set()
    for path, title in withheld.items():
        found.add(path)
        found.add(path.removeprefix("Knowledge Base/"))
        if title and title not in visible_titles:
            found.add(title)
    return withheld, found


def delete_pages(root, paths):
    """Make the vault one that never held `paths`: delete them, derive the commit, and remove their files and the
    folders that held nothing else, so no projection or empty folder of theirs remains."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        write.commit(bound, write.StoreChange(
            write.Origin.GOVERNED, "visibility parity",
            deletes=tuple(write.PageDelete(path) for path in sorted(paths)),
        ))
        derivation.drain(root, bound)
    for path in paths:
        (root / path).unlink(missing_ok=True)
        folder = (root / path).parent
        while folder != root and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent


def external_answer(command, root, arguments, source_schema):
    clear_reader_caches(root)
    with request_scope(EXTERNAL):
        return comparable(answer(command, root, arguments, source_schema, store=True))


@pytest.mark.parametrize("sample", sorted(READ_INVOCATIONS))
def test_each_registered_read_answers_as_if_the_withheld_pages_were_absent(vault, monkeypatch, request, sample):  # noqa: F811
    """A withheld page reaches a filtering caller by name, title, count, rank or link resolution."""
    assert sample in SAMPLES, f"registered read invocation {sample} has no sample"
    command, arguments, source_schema = prepare_sample(vault, monkeypatch, request, sample)
    assert migrate_apply(vault) == 0
    withheld, names = canaries(vault)
    assert withheld, "the read-surface policy withholds no page from the external caller"

    full = external_answer(command, vault, arguments, source_schema)
    text = json.dumps(full, sort_keys=True)
    assert not sorted(name for name in names if name in text), f"the answer names a withheld page: {text}"

    # A withheld page that feeds the schema or the access policy stays: deleting it would change what is withheld.
    content = {path for path in withheld if not rederive.is_overlay_source(vault, path)}
    assert content, "the read-surface policy withholds no content page from the external caller"
    delete_pages(vault, content)
    with closing(connection.open_reader(connection.store_path(vault))) as reader:
        assert not reader.execute(
            f"SELECT 1 FROM store_pages WHERE path IN ({','.join('?' for _ in content)})", sorted(content),
        ).fetchall()
    absent = external_answer(command, vault, arguments, source_schema)
    fields = DIFFERENCES.get(sample, ((), ""))[0]
    assert without(absent, fields) == without(full, fields)
