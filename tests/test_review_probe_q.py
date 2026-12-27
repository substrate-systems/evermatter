"""Round 4 probe: the worker's text encoder was busy or warming (Q). The worker compiles first, because a whole packet is kept and served again."""
from collections import Counter

import pytest
from test_review_probe_n import asked, judged, larger  # noqa: F401

from evermatter import working_set_runtime


@pytest.mark.parametrize("form", ["compact", "full", "rest"])
def test_q1(larger, monkeypatch, form):  # noqa: F811
    seen, shown = Counter(), 0
    for room in (3000, 6000, 8000):
        cut = {state: asked(larger, monkeypatch, room, form, encoder=state) for state in ("busy", "warming")}
        engine, kept = asked(larger, monkeypatch, room, form, encoder="ready")
        again, whole = asked(larger, monkeypatch, room, form, encoder="ready")
        found, bad = judged(form, again, whole, engine, kept)
        seen["control: a whole worker", found.verdict, bool(bad)] += 1
        for state, (worker, left) in cut.items():
            found, bad = judged(form, worker, left, engine, kept)
            from evermatter.read_door_shadow import asks_again
            seen[state, found.verdict, bool(bad), asks_again(found)] += 1
            if shown < 2:
                shown += 1
                print(f"Q1 {form} {state} room {room}: {found.verdict} forbids {bad[:6]} | marks {[one[:90] for one in left if one.startswith(('python_', 'recall_gaps'))]}"
                      f" | generation {(worker.get('generation') or (worker.get('diagnostics') or {}).get('generation') or {}).get('semantic_evidence')}")
    print("Q1", form, "SUM", dict(seen))
