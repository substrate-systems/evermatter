"""How long an owner's reads take through the real service, answered by the engine and by Python.

`latency-measurements.yml` runs this each night. No pull request waits for it, because a shared computer's times vary.
"""

from __future__ import annotations

import statistics
import time

import pytest
from test_read_door_recall import ON as RECALL
from test_read_door_recall import recall
from test_read_door_search import ON as SEARCH
from test_read_door_search import search
from test_read_door_service import created, store_mode_service
from test_read_door_service import query as rows  # noqa: F401 - the collection of six records
from test_read_engine import built_engine  # noqa: F401

pytestmark = pytest.mark.timeout(1800)
ON = {**SEARCH, **RECALL}
NOTES, CALLS = 120, 15
#: No read may take longer than this, whoever answers it.
CEILING_MS = 1_000
#: The engine may be this much slower than Python before it is a fault and not the computer's own unrest.
SLACK, UNREST_MS = 1.25, 20


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine):  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("times"), built_engine) as found:
        found.running(**ON)
        found.owner = found.token()
        found.page = created(found, "Retry policy", "Keep retries bounded #reliability")
        for n in range(NOTES):
            found.mcp("create_note", {
                "title": f"Station {n}", "type": "insight", "unlinked_reason": "standalone",
                "content": (f"# Station {n}\n\n## Observations\n\n- [operating constraint] Station {n} keeps its retries "
                            f"below {n % 9 + 2} and waits as in [[Retry policy]].\n"),
            }, found.owner)
        found.until(lambda: f"Station {NOTES - 1}" in search(found, f"Station {NOTES - 1}")().text, 300)
        yield found


def _times(service, calls, way: str | None) -> dict[str, list[float]]:
    """The milliseconds of each call, once the process that should answer it does so. Without a ``way`` no door runs."""
    found = {}
    for name, call in calls.items():
        found[name] = spent = []

        def timed(call=call) -> tuple:
            began = time.perf_counter()
            return call(), (time.perf_counter() - began) * 1_000

        if way is None:
            service.until(lambda call=call: call().status_code == 200, 180)
            for _ in range(CALLS):
                answer, took = timed()
                assert answer.status_code == 200, (name, answer.text[:400])
                spent.append(took)
            continue
        service.until(lambda call=call: service.through(call)[1] == way, 180)
        others = []
        while len(spent) < CALLS:
            (answer, took), taken = service.through(timed)
            assert answer.status_code == 200, (name, answer.text[:400])
            if taken == way:
                spent.append(took)
            else:  # a busy computer may send a read the other way once
                others.append(taken)
                assert len(others) < CALLS, (name, others)
    return found


def test_the_engine_answers_each_read_as_fast_as_python(service, rows):  # noqa: F811
    """Catches a release whose engine keeps an owner waiting longer than Python did."""
    calls = {
        "a page": lambda: service.post_mcp("read_page", {"page": service.page["path"]}, service.owner),
        "a query": rows(columns=["slug", "word_count"]),
        "a search": search(service, "retries policy"),
        "a recall": recall(service, "What is our retry policy?"),
    }
    took: dict[tuple[str, str], list[float]] = {}
    for _ in range(2):  # one after the other twice, so that a slow minute of the computer does not fall on one alone
        for by, settings, way in (("engine", ON, "served"), ("python", {}, None)):
            service.running(**settings)
            for name, spent in _times(service, calls, way).items():
                took.setdefault((name, by), []).extend(spent)
    told = {key: (statistics.median(spent), sorted(spent)[int(len(spent) * 0.95)]) for key, spent in took.items()}
    for (name, by), (median, late) in sorted(told.items()):
        print(f"READ-TIME {name}, {by}: median {median:.0f} ms, 95th percentile {late:.0f} ms, {2 * CALLS} calls")
    slow = {name: told[name, "engine"] for name in calls
            if told[name, "engine"][0] > told[name, "python"][0] * SLACK + UNREST_MS or told[name, "engine"][1] > CEILING_MS}
    assert not slow, told
