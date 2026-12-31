cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
cat > tests/test_pass_pace.py <<'P'
"""How long a release's pass over every page takes on an invented vault, as the store thread runs it."""
import sys
import threading
import time
from pathlib import Path

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import initialize_backend, prepare_vault
from _vault_backend import vault_backend as vault_backend
from test_vault_store_rederive import store_writer

from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation, rederive

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from synth_vault import gen_dense_vault  # noqa: E402


def one_pass(root, name, busy):
    done = threading.Event()

    def spin():
        while not done.is_set():
            sum(range(1000))

    threads = [threading.Thread(target=spin, daemon=True) for _ in range(busy)]
    with library_scope(), store_writer(root) as writer:
        with writer.handle.transaction(collection_free=True) as tx:
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                       (str(rederive.OWNER_SCHEMA_VERSION - 1), rederive.OWNER_SCHEMA))
        for thread in threads:
            thread.start()
        began, batches, held = time.monotonic(), 0, []
        try:
            while True:
                at = time.monotonic()
                with derivation.scope(root):
                    outcome = rederive.settle(root, writer, deadline=at + derivation.SLICE_SECONDS)
                held.append(time.monotonic() - at)
                batches += 1
                if outcome != rederive.ADVANCED:
                    break
                if time.monotonic() - began > 900:
                    outcome = "time limit"
                    break
        finally:
            done.set()
        spent = time.monotonic() - began
        pages = writer.connection.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0]
        cursor = writer.connection.execute("SELECT value FROM store_meta WHERE key = ?", (rederive.PASS,)).fetchone()
        reached = pages if cursor is None else writer.connection.execute(
            "SELECT COUNT(*) FROM store_pages WHERE path <= json_extract(?, '$.after')", cursor).fetchone()[0]
    held.sort()
    print(f"PASS {name}: {outcome}, {reached} of {pages} pages in {spent:.1f} s, {batches} batches, "
          f"{1000 * spent / max(1, reached):.1f} ms a page, a batch {held[len(held) // 2]:.2f} s in the middle, {held[-1]:.2f} s at most")


@pytest.mark.parametrize("pages", [2000, 8000])
def test_pace(tmp_path, vault_backend, pages):
    if vault_backend == "file":
        pytest.skip("a pass runs in the store alone")
    root = tmp_path / "vault"
    root.mkdir()
    gen_dense_vault(root, pages, links_per_note=8, sources=40, relations=True, ids=True)
    initialize_backend(root)
    prepare_vault(root)
    one_pass(root, f"{pages} pages, quiet", 0)
    one_pass(root, f"{pages} pages, one busy thread", 1)
P
timeout 4500 python -m pytest -q -s -x -p no:cacheprovider --basetemp "$T/bt" --timeout=4000 tests/test_pass_pace.py > "$T/out" 2>&1; R=$?
grep -aE "PASS |passed|failed|^E  " "$T/out" | cut -c1-260 | head -40; exit $R
