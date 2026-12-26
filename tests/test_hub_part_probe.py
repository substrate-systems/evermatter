"""Run only the hub part of the served save drill, with its own check."""
import json
import os

import pytest
import test_served_write_load as drill
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401


@pytest.mark.timeout(5400)
def test_hub_part(stored, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_METRICS", raising=False)
    contract = drill.load_contract()
    target = contract.references[contract.references["served-write-load"]["load_target"]]
    pages, links = target["pages_min"], target["hub_links_min"]
    drill.prepare_seed(stored, pages, links, 5)
    hold = drill.lineage_hub_holds(stored, pages, links, tmp_path, monkeypatch)
    with open(os.environ["HUB_OUT"], "a") as out:
        out.write("PART " + json.dumps({"pages": pages, "links": links, **hold}, default=str) + "\n")
    drill.check_lineage_hub(hold, contract)
