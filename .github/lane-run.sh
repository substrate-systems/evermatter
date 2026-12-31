cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
cat > tests/test_save_profile.py <<'P'
"""Where the computing time of a store-mode save goes, and what part of it grows with the length of the page."""
import cProfile
import pstats
import statistics
import time

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_cost as cost
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401

from evermatter import commands
from evermatter.collection_store import runtime

stored, writer, served = read_write.stored, read_write.writer, write_path.served
ROUNDS = 8


def page(root, title, lines):
    body = "\n".join(f"- [finding] Line {n} of the tide ledger holds mark {n * 7}. #tide ^line-{n}" for n in range(lines))
    return commands.op_remember(
        root, title=title, summary="A page of the save profile.", content=f"## Observations\n\n{body}\n",
        relation_disposition="reviewed_none", relation_review_reason="a page of the save profile")["path"]


def edit(root, path, turn):
    was = "holds mark 14." if turn == 0 else f"holds mark 14 turn {turn - 1}."
    commands.op_edit_memory(root, path=path, why="the save profile", operation={
        "kind": "replace_string", "old_string": f"Line 2 of the tide ledger {was}",
        "new_string": f"Line 2 of the tide ledger holds mark 14 turn {turn}."})


def table(name, profile):
    stats = pstats.Stats(profile)
    total = stats.total_tt
    rows = [(cum, own, calls, f"{file.split('/src/')[-1].split('/lib/')[-1]}:{line}:{func}")
            for (file, line, func), (_, calls, own, cum, _) in stats.stats.items()]
    print(f"SAVE {name} profiled {1000 * total / ROUNDS:.0f} ms a save")
    for cum, own, calls, where in sorted((row for row in rows if "evermatter/" in row[3]), reverse=True)[:45]:
        print(f"SAVE CUM {name} {1000 * cum / ROUNDS:7.1f} ms {calls / ROUNDS:9.1f} calls {where}")
    for cum, own, calls, where in sorted(rows, key=lambda row: -row[1])[:25]:
        print(f"SAVE OWN {name} {1000 * own / ROUNDS:7.1f} ms {calls / ROUNDS:9.1f} calls {where}")


@pytest.mark.timeout(3000)
@pytest.mark.parametrize("pages", [500, 4000])
def test_profile(served, writer, pages):  # noqa: F811
    for start in range(1, pages, 500):
        cost.grow(writer, start, 500)
    runtime._SERVING.pop(served, None)
    cost.edit(served, cost.create(served, "Warm-up"))
    for lines in (5, 50, 500, 2000):
        path = page(served, f"Ledger of {lines}", lines)
        edit(served, path, 0)
        cpu, wall = [], []
        for turn in range(1, ROUNDS + 1):
            at, cpu_at = time.perf_counter(), time.thread_time()
            edit(served, path, turn)
            cpu.append(1000 * (time.thread_time() - cpu_at))
            wall.append(1000 * (time.perf_counter() - at))
        print(f"SAVE {pages} pages, page of {lines} lines: computing {statistics.median(cpu):.0f} ms, "
              f"in all {statistics.median(wall):.0f} ms, most {max(wall):.0f} ms")
        if lines in (5, 500):
            profile = cProfile.Profile()
            profile.enable()
            for turn in range(ROUNDS + 1, 2 * ROUNDS + 1):
                edit(served, path, turn)
            profile.disable()
            table(f"{pages}/{lines}", profile)
P
timeout 3400 python -m pytest -q -s -p no:randomly -p no:cacheprovider --basetemp "$T/bt" tests/test_save_profile.py > "$T/out" 2>&1; R=$?
grep -aE "^\.?SAVE |passed|failed|^E  |^FAILED" "$T/out" | cut -c1-230 | head -330; exit $R
