"""Round 4 probe: a recall that ran out of time and leaves no mark of it (R)."""
from collections import Counter

from test_review_probe_n import asked, judged, larger  # noqa: F401

from evermatter import read_door


def test_r1(larger, monkeypatch):  # noqa: F811
    asked(larger, monkeypatch, 6000, "rest")
    engine, kept = asked(larger, monkeypatch, 6000, "rest")
    seen, shown = Counter(), 0
    for step in range(60):
        seconds = 1.001 + 0.002 * step
        try:
            worker, left = asked(larger, monkeypatch, 6000, "rest", seconds=seconds)
        except Exception as error:  # noqa: BLE001
            seen["no reply " + type(error).__name__] += 1
            continue
        cut = read_door.mark({"kind": read_door.CUT_SEARCH}) in left
        found, bad = judged("rest", worker, left, engine, kept)
        why = (worker.get("abstention") or {}).get("reason")
        seen["marked as cut" if cut else "not marked", why, found.verdict, bool(bad)] += 1
        if bad and not cut and shown < 6:
            shown += 1
            print(f"R1 {seconds:.3f} s not marked: {found.verdict} | abstention {worker.get('abstention')} | limits {worker.get('limits')} | missing {worker.get('missing')}"
                  f" | budget {worker.get('request_budget')} | says {str(worker.get('user_summary'))[:160]}")
    print("R1 SUM", dict(seen))
