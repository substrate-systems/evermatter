cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
cat > tests/test_map_stage_times.py <<'P'
"""Where the graph map spends its time on a large invented vault in the store."""
import cProfile
import io
import os
import pstats
import sys
import time
from pathlib import Path

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import initialize_backend, prepare_vault
from _vault_backend import vault_backend as vault_backend
from test_governance_egress import write_rule, write_scope

from evermatter import commands, epistemic_graph, find, request_budget, viewer_map
from evermatter.governance.principal import library_scope

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from synth_vault import gen_dense_vault  # noqa: E402

MARKS = []
REAL = request_budget.RequestBudget.can_afford


def marking(self, reserve):
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_name in ("in_time", "expired", "preparation_check", "<lambda>"):
        frame = frame.f_back
    if frame is not None and frame.f_code.co_filename.endswith("viewer_map.py"):
        MARKS.append((time.perf_counter(), frame.f_lineno))
    return REAL(self, reserve)


def once(root, name, seconds, profile=False):
    MARKS.clear()
    os.environ["EVERMATTER_VIEWER_MAP_BUDGET_SECONDS"] = str(seconds)
    profiler = cProfile.Profile() if profile else None
    began = time.perf_counter()
    with library_scope():
        if profiler:
            profiler.enable()
        out = commands.op_viewer_map(root, max_nodes=200)
        if profiler:
            profiler.disable()
    ended = time.perf_counter()
    print(f"MAP {name}: {ended - began:.2f} s, {out['state']}, observed {out['counts']['observed_nodes']}, "
          f"drawn {out['counts']['drawn_nodes']}, cut {[(t['stage'], t['reason']) for t in out['truncation']]}")
    spent, last = {}, began
    for at, line in MARKS:
        total, times = spent.get(line, (0, 0))
        spent[line] = (total + at - last, times + 1)
        last = at
    for line, (total, times) in sorted(spent.items(), key=lambda item: -item[1][0])[:6]:
        print(f"MAP    {total:6.2f} s before line {line} ({times} checks)")
    if profiler:
        text = io.StringIO()
        pstats.Stats(profiler, stream=text).sort_stats("cumulative").print_stats(12)
        print("\n".join("MAP " + line[:150] for line in text.getvalue().splitlines()[6:]))


@pytest.mark.parametrize("ruled", [False, True])
@pytest.mark.parametrize("pages", [6000])
def test_times(tmp_path, vault_backend, monkeypatch, pages, ruled):
    root = tmp_path / "vault"
    root.mkdir()
    gen_dense_vault(root, pages, links_per_note=8, sources=40, relations=True, ids=True)
    if ruled:
        write_scope(root)
        write_rule(root, ceiling=0)
    initialize_backend(root)
    if vault_backend == "file":
        epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
    prepare_vault(root)
    find.evict_resolver_caches(root)
    find.recall_resolver_snapshot(root)
    monkeypatch.setattr(request_budget.RequestBudget, "can_afford", marking)
    print(f"\nMAP ==== {vault_backend}, {pages} pages, a rule: {ruled}")
    once(root, "cold", 3.5)
    once(root, "warm", 3.5)
    once(root, "long", 60, profile=vault_backend == "store")
P
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -40; }
run "new code" tests/test_viewer_map.py tests/test_derived_identifier_egress.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_no_answer_confirms_a_guess.py tests/test_page_deciders.py tests/test_parser_pass_serving.py tests/test_related_job_routes.py tests/test_vault_store_read_surface.py tests/test_vault_store_structure_readers.py tests/test_vault_store_visibility_parity.py
run "guards" $(grep -v '^#' tests/pr_guard_modules.txt | tr '\n' ' ')
echo "=== times"
timeout 1500 python -m pytest -q -s -x -p no:cacheprovider --basetemp "$T/bt" --timeout=1200 tests/test_map_stage_times.py > "$T/out" 2>&1; R=$?
grep -aE "^MAP|passed|failed|^E  " "$T/out" | cut -c1-240 | head -400
exit $R
