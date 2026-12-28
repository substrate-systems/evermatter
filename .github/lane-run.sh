#!/bin/bash
# What a restricted read costs while many withheld saves wait, for a reader with no bound writer.
set -u
cd "$W"
export TMPDIR=$T EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONPATH=tests COST_FILE=$T/cost.txt
cat > tests/test_cost_of_waiting_saves.py <<'PY'
import os
import statistics
import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import run_owed_work
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_relationships import SIGNAL, _claim_with_stored_links
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands
from evermatter.collection_store import preview
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, write
from evermatter.vault_store import read as store_read

BEGAN = time.monotonic()


def say(text):
    with open(os.environ["COST_FILE"], "a") as out:
        out.write(f"[{time.monotonic() - BEGAN:5.0f} s] {text}\n")


@pytest.mark.timeout(660)
@pytest.mark.parametrize("label", ["tags: [secret]", "sensitivity: [health]"])
def test_cost(served, writer, monkeypatch, label):  # noqa: F811
    say(f"{label}: set up")
    restrict_external(served, label)
    _claim_with_stored_links(served, writer, 1)
    say(f"{label}: the claim is saved")
    run_owed_work(served, writer)
    readers = {
        "search": lambda: commands.op_ask_memory(served, query="lamp", mode="keyword", graph=False),
        "graph": lambda: commands.op_graph_context(served, path=SIGNAL),
        "links": lambda: commands.op_list_inbound_links(served, target=SIGNAL),
        "recall": lambda: commands.op_activate_context(served, turn="When do I light the lamp?"),
    }
    real, waiting, waiting_pages = store_read._a_visible_page_waits, 0, derivation.waiting_pages
    looks = []

    def counted(conn, *, after, limit):
        if not after:
            looks.append(limit)
        return waiting_pages(conn, after=after, limit=limit)

    monkeypatch.setattr(derivation, "waiting_pages", counted)
    for wanted in (0, 1000, 5000, 20000):
        with monkeypatch.context() as parked:
            parked.setattr(derivation, "committed", lambda *_a, **_k: None)
            while waiting < wanted:
                step = range(waiting, min(waiting + 1000, wanted))
                write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record places.", puts=tuple(
                    write.PagePut(f"Knowledge Base/Charts/Pier {n:05}.md", f"---\n{label}\n---\n\n# Pier\n".encode()) for n in step)))
                waiting = step.stop
            say(f"{label}: {wanted} withheld saves wait")
            for name, read in readers.items():
                for how, look in (("without", lambda _root: False), ("with", real)):
                    parked.setattr(store_read, "_a_visible_page_waits", look)
                    spent = []
                    for _ in range(4):
                        looks.clear()
                        with preview.unbound(), request_scope(EXTERNAL), store_read.request_snapshot(served):
                            at = time.perf_counter()
                            try:
                                reply = read()
                            except Exception as error:  # noqa: BLE001
                                reply = {"error": repr(error)[:200]}
                            spent.append((time.perf_counter() - at) * 1000)
                    say(f"{label}: {wanted} wait, {name} {how} the look: first {spent[0]:.1f} ms, median {statistics.median(spent[1:]):.1f} ms, "
                        f"looks {len(looks)}, notice {bool(reply.get('notice'))}, error {reply.get('error')}")
PY
timeout 780 python -m pytest -q -p no:cacheprovider -o faulthandler_timeout=200 -n 2 --basetemp "$T/cost" \
  tests/test_cost_of_waiting_saves.py > "$T/cost.log" 2>&1; got=$?
sort "$COST_FILE" -k3
tail -4 "$T/cost.log" | cut -c1-300
[ "$got" = 0 ] || grep -aE -A40 -m3 "Timeout|most recent call first" "$T/cost.log" | cut -c1-200 | head -120
exit $got
