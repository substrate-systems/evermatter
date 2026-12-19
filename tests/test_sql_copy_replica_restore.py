"""A holder adopting a newer replica must read it even if the old SQL copy still exists."""

from pathlib import Path

import pytest
from test_collection_store_s1_gate import (  # noqa: F401  (fixtures)
    KEY,
    _handoff_on_b,
    run_host,
)
from test_collection_store_s1_gate import (
    ab as ab,
)
from test_collection_store_s1_gate import (
    abc as abc,
)
from test_query_engine_governed_sql import (  # noqa: F401  (autouse fixtures that turn the mode on)
    owner,
    sql_config,
)

from evermatter.collection_store import schema
from evermatter.collection_store.preview import preview_store
from evermatter.query_engine import sql_policy
from evermatter.record_memory import record_memory

pytestmark = pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")


def test_a_replica_replacing_the_local_store_does_not_read_its_old_sql_copy(abc, tmp_path):
    query = {"version": 1, "sql": "SELECT title FROM Work ORDER BY title"}

    def read():
        with preview_store(abc.root, abc.manager._collection_store):
            return record_memory(abc.root, "query", query=query)

    assert read()["rows"] == [["Canonical"]]
    cached = read()
    assert cached["sources"][0]["cached"] is True
    copy_directory = Path(f"{abc.session.path}.sql-copies")
    kept = set(copy_directory.glob("*.sqlite"))
    assert kept
    original = abc.meta()[schema.META_INSTANCE_ID]
    abc.release()

    status, _, _ = run_host(tmp_path, tmp_path / "state-b", "host-b", _handoff_on_b)
    assert status == {"status": "admitted"}
    assert abc.write_c(KEY, "Back on A")["outcome"] == "committed"
    assert abc.meta()[schema.META_INSTANCE_ID] != original
    assert kept <= set(copy_directory.glob("*.sqlite"))
    restored = read()
    assert restored["rows"] == [["Back on A"], ["Canonical"], ["From B"]]
    assert restored["sources"][0]["cached"] is False
