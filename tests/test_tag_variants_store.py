"""Tag usage in a store-mode vault, where every caller's count, the owner's too, passes a release filter."""

from contextlib import nullcontext

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import lexstore, tag_variants
from evermatter.collection_store.preview import preview_store
from evermatter.governance import egress
from evermatter.governance.principal import request_scope
from evermatter.vault_store import write


def _note(name, tags):
    rel = f"Knowledge Base/Notes/{name}.md"
    return put(rel, f"---\ntype: insight\ntitle: {name}\ntags: [{tags}]\n---\nPlain body text.\n".encode())


def test_a_store_vault_counts_each_caller_by_one_set_decision(stored, writer, monkeypatch):  # noqa: F811
    """The counts are the ones a per-page answer gives, so a withheld page counts as if it were absent.

    Deciding each tagged page on its own cost one store decision per page on every save.
    """
    for index in range(4):
        write.commit(writer, _note(f"plural-{index}", "failures"))
    for index in range(3):
        write.commit(writer, _note(f"secret-{index}", "failure, secret"))
    restrict_external(stored, 'tags: ["secret"]')
    assert lexstore.get_store(stored).rebuild_atomic()
    counted = {}
    sets = []
    admitted = egress.admitted
    monkeypatch.setattr(egress, "admitted", lambda keep, paths, **kw: sets.append(list(paths)) or admitted(keep, sets[-1], **kw))
    for caller, scope in (("owner", None), ("external", EXTERNAL)):
        with preview_store(stored, writer.handle), request_scope(scope) if scope is not None else nullcontext():
            keep = egress.restricted_release_filter(stored)
            assert keep is not None, "a bound writer filters every caller"
            decisions = []

            def one_page(path, keep=keep, decisions=decisions):
                decisions.append(path)
                return keep(path)

            # A plain function offers no admission, so it takes the per-page loop.
            one_by_one = tag_variants._usage(stored, one_page)
            tag_variants._INDEX_CACHE.clear()
            sets.clear()
            as_a_set = tag_variants.usage(stored)
        # Every tagged page is decided in one set request, never one request per page.
        assert len(sets) == 1 and len(sets[0]) == len(decisions) >= 7
        assert as_a_set.spellings == one_by_one.spellings
        assert as_a_set.forms == one_by_one.forms
        counted[caller] = as_a_set.spellings
    assert counted["owner"] == {"failures": 4, "failure": 3, "secret": 3}
    assert counted["external"] == {"failures": 4}
