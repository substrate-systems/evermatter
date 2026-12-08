"""Scoped timing for query-centred lead excerpts on generated vaults.

Prints raw JSON only; the repository records no measured values. Run with a temporary
XDG_STATE_HOME/EVERMATTER_STATE_ROOT, away from any live service state.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tests"))

from conftest import FIXTURE_VAULT, initialize_vault_state_offline  # noqa: E402
from test_context_catalogue import INSIGHTS, _built, _write  # noqa: E402
from test_context_views import OWNER  # noqa: E402

from evermatter import commands, context_task, find_results, lexstore  # noqa: E402
from evermatter.governance import principal  # noqa: E402
from evermatter.writer_lease import invoke_command  # noqa: E402

TURN = "What did the lantern workshop decide about the beacon rotation?"
ANSWER = "The beacon rotation workshop decided to keep the winter schedule unchanged.\n"


def _page_text(answer_at: float, size: int) -> str:
    filler_unit = (
        "The lantern workshop keeps careful notes about hinges, oil, glazing, rope, shelving, "
        "repairs, weather, inventory and ordinary maintenance. "
    )
    filler_len = int(size * answer_at)
    text = (filler_unit * (filler_len // len(filler_unit) + 1))[:filler_len] + "\n"
    text += ANSWER
    while len(text) < size:
        text += filler_unit[: min(len(filler_unit), size - len(text))]
    return text


def _make_vault(root: Path, size: int) -> Path:
    vault = root / f"vault-{size}"
    shutil.copytree(FIXTURE_VAULT, vault)
    initialize_vault_state_offline(vault, source="generated excerpt benchmark fixture")
    for index in range(12):
        rel = f"{INSIGHTS}/lantern-workshop-{index}.md"
        body = _page_text(0.25 + (index % 5) * 0.12, size)
        _write(
            vault,
            rel,
            f"---\ntype: insight\nstatus: active\n---\n\n# lantern-workshop-{index}\n\n{body}",
        )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return vault


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=7)
    args = parser.parse_args()
    os.environ["EVERMATTER_ACTIVATION_PACKET"] = "maps"
    os.environ["EVERMATTER_ACTIVATION_TURN_SLICE"] = "off"
    command = next(
        command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context"
    )
    original_compile = context_task.compile_context
    original_query = find_results.query_excerpt
    original_lead = context_task._lead_excerpt
    report = {}
    with tempfile.TemporaryDirectory(prefix="excerpt-bench-") as tmp:
        for size in (20_000, 200_000):
            vault = _make_vault(Path(tmp), size)
            compile_times: list[float] = []
            excerpt_times: list[float] = []

            def timed_compile(*cargs, _times=compile_times, **ckwargs):
                start = time.perf_counter()
                try:
                    return original_compile(*cargs, **ckwargs)
                finally:
                    _times.append(time.perf_counter() - start)

            def timed_query(*qargs, _times=excerpt_times, **qkwargs):
                start = time.perf_counter()
                try:
                    return original_query(*qargs, **qkwargs)
                finally:
                    _times.append(time.perf_counter() - start)

            def timed_lead(*largs, _times=excerpt_times, **lkwargs):
                start = time.perf_counter()
                try:
                    return original_lead(*largs, **lkwargs)
                finally:
                    _times.append(time.perf_counter() - start)

            context_task.compile_context = timed_compile
            find_results.query_excerpt = timed_query
            context_task._lead_excerpt = timed_lead
            try:
                with principal.request_scope(OWNER):
                    invoke_command(command, vault, turn=TURN, max_chars=8000)  # warm
                    compile_times.clear()
                    excerpt_times.clear()
                    for _ in range(args.runs):
                        invoke_command(command, vault, turn=TURN, max_chars=8000)
            finally:
                context_task.compile_context = original_compile
                find_results.query_excerpt = original_query
                context_task._lead_excerpt = original_lead
            report[str(size)] = {
                "compile_median_seconds": statistics.median(compile_times),
                "excerpt_call_median_seconds": statistics.median(excerpt_times)
                if excerpt_times
                else None,
                "compile_calls": len(compile_times),
                "excerpt_calls": len(excerpt_times),
            }
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
