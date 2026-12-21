"""The installed door summary a maintainer reads before arming a recall door.

A wrong summary arms a door on a bar the service never met, or hides a door that has no calls.
These tests write a ledger and a hook log in the service's own formats and read them back.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path

from evermatter.recall_canary import CANARY_CLIENT_NAME, argument_parser
from evermatter.recall_door_summary import summarize

NOW = time.time()


def ledger_row(tool: str, rendering: str | None, ms: float, *, ago: float = 60.0, client: str = "a-client") -> str:
    at = dt.datetime.fromtimestamp(NOW - ago, dt.UTC).isoformat(timespec="milliseconds")
    return json.dumps({"ts_utc": at, "tool": tool, "rendering": rendering, "total_ms": ms, "duration_ms": ms,
                       "client_name": client, "outcome": "ok"})


def hook_line(state: str, *, ago: float = 60.0) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - ago))
    return f"{stamp} nudge fired | lane=mcp hits=2 session={state}"


def write(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def doors(summary: dict) -> dict:
    return {entry["door"]: entry for entry in summary["doors"]}


def test_each_door_reports_its_p95_over_the_window_without_canary_calls(tmp_path):
    rows = [ledger_row("read_memory", "read_page", float(ms)) for ms in range(1, 101)]
    rows += [ledger_row("read_memory", "read_page", 9000.0, client=CANARY_CLIENT_NAME)]
    rows += [ledger_row("read_memory", "read_page", 9000.0, ago=3 * 86400)]
    rows.insert(0, ledger_row("bootstrap", "read_instructions", 5.0, ago=2 * 86400))
    summary = summarize(write(tmp_path / "ledger.jsonl", rows), [], now=NOW)
    read_page = doors(summary)["read_page"]
    assert (read_page["state"], read_page["samples"], read_page["p95_ms"]) == ("measured", 100, 95.0)
    assert read_page["live_bars"] == [{"bar": "programme-public-warm", "threshold_ms": 1000, "min_samples": 30,
                                       "met": True}]
    assert summary["ledger_coverage"] == "complete"
    # No call in the window is a visible state, never a p95 of zero.
    search = doors(summary)["search_memory"]
    assert (search["state"], search["samples"], search["p95_ms"], search["live_bars"][0]["met"]) == \
        ("no-samples", 0, None, None)
    assert summary["gates"] is False


def test_a_live_miss_is_stated_with_its_p95_and_count(tmp_path):
    rows = [ledger_row("read_memory", "read_page", 1500.0 if index % 10 == 0 else 80.0) for index in range(40)]
    entry = doors(summarize(write(tmp_path / "ledger.jsonl", rows), [], now=NOW))["read_page"]
    assert (entry["samples"], entry["p95_ms"], entry["live_bars"][0]["met"]) == (40, 1500.0, False)


def test_a_ledger_that_starts_inside_the_window_is_marked_partial(tmp_path):
    summary = summarize(write(tmp_path / "ledger.jsonl", [ledger_row("bootstrap", "read_instructions", 4.0)]),
                        [], now=NOW)
    assert summary["ledger_coverage"] == "partial"


def test_a_missing_ledger_or_hook_log_is_unavailable_not_zero(tmp_path):
    summary = summarize(tmp_path / "absent.jsonl", [tmp_path / "absent.log"], now=NOW)
    assert summary["ledger_coverage"] == "unavailable"
    assert {entry["state"] for entry in summary["doors"]} == {"unavailable"}
    assert summary["hook"]["state"] == "unavailable" and summary["hook"]["ready_share"] is None


def test_the_hook_ready_share_counts_on_time_states_across_client_homes(tmp_path):
    first = write(tmp_path / "a.log", [hook_line("ready"), hook_line("unchanged"), hook_line("timeout"),
                                       "2026-01-01 00:00:00 session start | lane=mcp hits=0 session=ready"])
    second = write(tmp_path / "b.log", [hook_line("cadence"), hook_line("timeout", ago=3 * 86400)])
    hook = summarize(tmp_path / "absent.jsonl", [first, second], now=NOW)["hook"]
    # `cadence` is the reply that follows a timeout, so it is not a ready state.
    assert hook["prompts"] == 4 and hook["ready_share"] == 0.5 and hook["live_ready_share"] == 0.95
    assert hook["met"] is False


def test_the_canary_adds_the_summary_and_decides_exactly_as_without_it(tmp_path, capsys):
    from evermatter.recall_canary import run_cli

    ledger = write(tmp_path / "ledger.jsonl", [ledger_row("read_memory", "read_page", 12.0)])
    plain = run_cli(argument_parser().parse_args([]))
    without = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    summarized = run_cli(argument_parser().parse_args(["--door-summary", "--ledger", str(ledger)]))
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summarized == plain
    assert report["check_verdict"] == without["check_verdict"] and report["failure"] == without["failure"]
    assert doors(report["door_summary"])["read_page"]["samples"] == 1
