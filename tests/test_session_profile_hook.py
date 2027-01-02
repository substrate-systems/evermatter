"""The `--session-profile` hook entry: the whole profile of the session's product, printed on its own.

The client runs this entry beside `--session-start` at every session start. The failures under test are the ones an
agent cannot see: a profile lost with a late packet, a gap that no line tells, a profile that neither entry prints
because each trusted the other, and a log row that calls a failed read an empty profile.
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import urllib.error
from pathlib import Path

import pytest
import test_native_session_context as native
from hook_requests import answer_requests
from test_native_session_context import (  # noqa: F401 - the autouse fixture
    SESSION,
    _log_text,
    _native_mode,
    _packet,
    _prompt,
    _Response,
    _session_start,
)

from evermatter import domain_profiles
from evermatter._hooks import evermatter_retrieve_nudge as hook

PAGE = "evermatter://memory/lantern"
GOALS = [f"Goal {number:02d} keeps the lantern lit." for number in range(1, 25)]


def _line(text: str, at: int = 0, **fields: object) -> dict:
    return {"ref": f"{PAGE}#g{at}", "categories": ["goal"], "text": text, **fields}


def _product(texts: list[str] = GOALS, **fields: object) -> dict:
    entry = {
        "domain": "lantern", "label": "Lantern", "role": "product", "pages": [PAGE],
        "lines": [_line(text, at) for at, text in enumerate(texts)], "live": len(texts), "omitted": 0, "unreadable": 0,
    }
    return {**entry, **fields}


def _named(label: str, role: str = "product") -> dict:
    return {
        "domain": label.lower(), "label": label, "role": role, "pages": [f"evermatter://memory/{label.lower()}"],
        "lines": [], "live": None, "omitted": None, "unreadable": None,
    }


def _reply(*entries: dict, **fields: object) -> dict:
    return {"state": "ready", "profiles": list(entries) or [_product()], "about": "The person's goals.", **fields}


def _short_packet() -> dict:
    """The recall packet of the same start: its profile holds the first two lines and says that 22 are left out."""
    return _packet(domain_profiles={
        "state": "ready", "about": "The person's goals.", "omitted": [], "selection": "none",
        "profiles": [{
            "domain": "lantern", "label": "Lantern", "state": "ready", "generation": "g", "omitted": 22,
            "lines": [_line(text, at) for at, text in enumerate(GOALS[:2])],
        }],
    })


def _service(monkeypatch: pytest.MonkeyPatch, *, profile: object = None, packet: object = None) -> list[tuple[str, dict]]:
    """A service with both routes. Each answer is a reply, or a callable that gives one or raises."""
    asked: list[tuple[str, dict]] = []

    def answer(request, timeout=None):
        route = request.full_url.rsplit("/", 1)[-1]
        asked.append((route, json.loads(request.data.decode("utf-8"))))
        reply = profile if route == "session_profile" else packet
        reply = reply() if callable(reply) else reply
        return _Response(json.dumps({"success": True, "data": reply}).encode("utf-8"))

    answer_requests(monkeypatch, answer)
    return asked


def _refused(status: int):
    def refuse():
        raise urllib.error.HTTPError("http://x", status, "no", {}, io.BytesIO(b""))

    return refuse


def _profile_start(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], source: str = "startup") -> str:
    event = {"hook_event_name": "SessionStart", "source": source, "session_id": SESSION, "cwd": "/tmp"}
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps(event)))
    assert hook.main(["--session-profile"]) == 0
    output = capsys.readouterr().out
    if not output.strip():
        return ""
    specific = json.loads(output)["hookSpecificOutput"]
    assert specific["hookEventName"] == "SessionStart"
    return specific["additionalContext"]


def _rows(tmp_path: Path) -> list[str]:
    try:
        return [row for row in _log_text(tmp_path).splitlines() if " session profile | " in row]
    except FileNotFoundError:
        return []


def _row(tmp_path: Path) -> dict[str, str]:
    (row,) = _rows(tmp_path)
    return dict(field.split("=") for field in row.partition(" | ")[2].split())


def _state(tmp_path: Path) -> dict[str, str]:
    """Every state file of the hook home by name, without the log."""
    home = tmp_path / "hook-home"
    return {
        path.name: path.read_text(encoding="utf-8") for path in home.rglob("*") if path.is_file() and path.suffix != ".log"
    } if home.exists() else {}


# --- the entry -------------------------------------------------------------------------------------------


def _owed(tmp_path: Path) -> bool:
    """Whether the start left a record, and only the one, that the session is owed its profile."""
    return [json.loads(text).get("owed") for text in _state(tmp_path).values()] == [True]


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_every_start_prints_the_whole_profile_from_one_request_that_names_only_the_work(
    monkeypatch, capsys, tmp_path, source,
) -> None:
    asked = _service(monkeypatch, profile=_reply())

    text = _profile_start(monkeypatch, capsys, source)

    assert [goal for goal in GOALS if goal in text] == GOALS
    ((route, body),) = asked
    assert route == "session_profile" and set(body) <= {"repositories", "repository", "workspace"} and body["workspace"]
    row = _row(tmp_path)
    assert (row["outcome"], row["shown"], row["live"], row["unreadable"]) == ("complete", "24", "24", "0")
    assert 0 <= int(row["ready_ms"]) < 5000


def test_a_start_with_profiles_switched_off_still_says_that_the_access_file_cannot_be_read(monkeypatch, capsys) -> None:
    _service(monkeypatch, packet=_packet(), profile={"state": "off", "access_warning": "the access file could not be read"})

    assert _profile_start(monkeypatch, capsys) == "- access rules: the access file could not be read\n"
    assert "the access file could not be read" not in _prompt(monkeypatch, capsys)


def test_a_long_warning_leaves_the_profile_its_room(monkeypatch, capsys) -> None:
    _service(monkeypatch, profile={**_reply(), "access_warning": "a rule is wrong " * 9000})

    text = _profile_start(monkeypatch, capsys)

    assert len(text) <= hook.HOOK_CONTEXT_MAX_CHARS and all(goal in text for goal in GOALS)


@pytest.mark.parametrize("reply", [{"state": "none", "profiles": []}, {"state": "unavailable", "profiles": []}, None])
def test_a_start_says_that_the_access_file_cannot_be_read(monkeypatch, capsys, reply) -> None:
    # Failure caught: the start said that no profile was found, and nobody learned that the access rules were not in force.
    warning = "_access.yaml cannot be opened, so its rules are not in force."
    _service(monkeypatch, profile={**(reply or _reply()), "access_warning": warning})

    first, *rest = _profile_start(monkeypatch, capsys).splitlines()

    assert first == f"- access rules: {warning}" and rest[0].startswith("- profiles: ")


def test_the_profile_is_printed_while_the_packet_is_still_out_and_the_packet_then_leaves_it_out(
    monkeypatch, capsys,
) -> None:
    printed: list[str] = []

    def packet() -> dict:
        # The other entry's whole run fits inside this fetch: it waits for nothing of the packet.
        printed.append(_profile_start(monkeypatch, capsys))
        return _short_packet()

    _service(monkeypatch, profile=_reply(), packet=packet)

    started = _session_start(monkeypatch, capsys)

    assert GOALS[23] in printed[0]
    assert "lantern lit" not in started and "Lantern" not in started and "The person's goals." not in started
    assert "Keep the source for each claim." in started and "Depot Ledger" in started


def test_only_the_printed_domain_is_left_out_of_the_packet(monkeypatch, capsys) -> None:
    packet = _short_packet()
    harbor = {"ref": "h.md#h", "categories": ["rule"], "text": "Moor at dusk."}
    packet["domain_profiles"]["profiles"].append(
        {"domain": "harbor", "label": "Harbor", "state": "ready", "generation": "h", "omitted": 0, "lines": [harbor]},
    )
    packet["domain_profiles"]["category_definitions"] = [
        {"category": "goal", "definition": "An aim."}, {"category": "rule", "definition": "A limit."},
    ]

    def answer() -> dict:
        _profile_start(monkeypatch, capsys)
        return packet

    _service(monkeypatch, profile=_reply(_product(), _named("Harbor")), packet=answer)

    started = _session_start(monkeypatch, capsys)

    assert "Moor at dusk." in started and "A limit." in started, "a profile that was only named is still shown"
    assert "lantern lit" not in started and "An aim." not in started


def test_a_profile_printed_before_this_start_hides_nothing(monkeypatch, capsys) -> None:
    """A record left by an earlier start of the same session must not cost the new context its profile."""
    _service(monkeypatch, profile=_reply(), packet=_short_packet())
    assert _profile_start(monkeypatch, capsys)
    time.sleep(0.01)

    assert GOALS[0] in _session_start(monkeypatch, capsys, source="compact")


def test_a_record_dated_ahead_of_the_clock_hides_nothing(monkeypatch, capsys) -> None:
    _service(monkeypatch, profile=_reply(), packet=_short_packet())
    hook._write_activation_value(
        hook._printed_profiles_path(SESSION), json.dumps({"at": time.time() + 3600, "domains": ["lantern"]}),
    )

    assert GOALS[0] in _session_start(monkeypatch, capsys)


def test_both_entries_at_the_same_moment_show_the_profile_twice_and_never_not_at_all(monkeypatch, capsys) -> None:
    """The start entry reads the record just before the other one writes it."""
    _service(monkeypatch, profile=_reply(), packet=_short_packet())
    real = hook._printed_profiles
    first: list[str] = []

    def read_then_print(session_id, since):
        seen = real(session_id, since)
        first.append(_profile_start(monkeypatch, capsys))
        return seen

    monkeypatch.setattr(hook, "_printed_profiles", read_then_print)

    started = _session_start(monkeypatch, capsys)

    assert GOALS[0] in started and GOALS[0] in first[0]


def test_the_profile_alone_reaches_the_agent_when_the_packet_fails(monkeypatch, capsys) -> None:
    _service(monkeypatch, profile=_reply(), packet=_refused(503))

    assert GOALS[23] in _profile_start(monkeypatch, capsys)
    assert _session_start(monkeypatch, capsys) == ""


@pytest.mark.parametrize("status,outcome", [(404, "no_path"), (500, "failed"), (401, "failed")])
def test_a_service_that_refuses_leaves_the_packets_profile_with_its_gap_counted(
    monkeypatch, capsys, tmp_path, status, outcome,
) -> None:
    asked = _service(monkeypatch, profile=_refused(status), packet=_short_packet())

    assert _profile_start(monkeypatch, capsys) == ""
    assert len(asked) == 1, "no second lane and no retry"
    # A service without the path has no profile to ask for again.
    assert _state(tmp_path) == {} if status == 404 else _owed(tmp_path), "no lane, back-off or token record"
    started = _session_start(monkeypatch, capsys)

    assert GOALS[0] in started and GOALS[2] not in started
    (gap,) = (line for line in started.splitlines() if "2 of 24 lines" in line)
    assert "22" in gap and gap.endswith(f"[{PAGE}]")
    row = _row(tmp_path)
    assert row["outcome"] == outcome and {row[name] for name in ("shown", "live", "unreadable")} == {"null"}


def test_neither_answer_leaves_both_entries_silent(monkeypatch, capsys, tmp_path) -> None:
    def down():
        raise urllib.error.URLError(ConnectionRefusedError())

    _service(monkeypatch, profile=down, packet=down)

    assert _profile_start(monkeypatch, capsys) == "" and _session_start(monkeypatch, capsys) == ""
    assert _row(tmp_path)["outcome"] == "failed" and _row(tmp_path)["ready_ms"] == "null"


@pytest.mark.parametrize("payload", [[], {"state": "ready"}, {"state": "ready", "profiles": [{}]}, {"state": "new"}])
def test_a_reply_the_entry_cannot_read_prints_nothing(monkeypatch, capsys, tmp_path, payload) -> None:
    _service(monkeypatch, profile=payload)

    assert _profile_start(monkeypatch, capsys) == ""
    assert _row(tmp_path)["outcome"] == "failed" and _row(tmp_path)["shown"] == "null"


def test_a_slow_service_ends_the_entry_at_its_budget(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr(hook, "SESSION_START_BUDGET_SECONDS", 0.5)
    release = threading.Event()
    _service(monkeypatch, profile=lambda: release.wait(10) and _reply())
    before = set(threading.enumerate())
    try:
        started = time.monotonic()
        text = _profile_start(monkeypatch, capsys)
        waited = time.monotonic() - started
    finally:
        release.set()
        for thread in set(threading.enumerate()) - before:
            thread.join(5)

    assert text == "" and 0.5 <= waited < 2.0
    assert _owed(tmp_path)
    assert _row(tmp_path) == {"outcome": "timeout", "shown": "null", "live": "null", "unreadable": "null", "ready_ms": "null"}


class _ClosedPipe(io.StringIO):
    def flush(self) -> None:
        raise BrokenPipeError


def test_an_entry_that_ends_before_its_print_is_done_records_no_printed_profile(monkeypatch, capsys, tmp_path) -> None:
    _service(monkeypatch, profile=_reply(), packet=_short_packet())
    event = {"hook_event_name": "SessionStart", "session_id": SESSION, "cwd": "/tmp"}
    with monkeypatch.context() as closed:
        closed.setattr(hook.sys, "stdin", io.StringIO(json.dumps(event)))
        closed.setattr(hook.sys, "stdout", _ClosedPipe())
        assert hook.main(["--session-profile"]) == 0

    assert _owed(tmp_path)
    assert (_row(tmp_path)["outcome"], _row(tmp_path)["shown"], _row(tmp_path)["live"]) == ("failed", "0", "24")
    assert GOALS[0] in _session_start(monkeypatch, capsys)


@pytest.mark.parametrize("setting,value", [
    ("EVERMATTER_RETRIEVE_INJECT", "working_set"),
    ("EVERMATTER_RETRIEVE_INJECT", "1"),
    ("EVERMATTER_RETRIEVE_INJECT", "0"),
    ("EVERMATTER_PROMINENCE", "off"),
    ("EVERMATTER_RETRIEVE_NUDGE_DISABLE", "1"),
])
def test_the_mode_and_the_level_decide_before_any_request(monkeypatch, capsys, tmp_path, setting, value) -> None:
    monkeypatch.setenv(setting, value)
    asked = _service(monkeypatch, profile=_reply())

    assert _profile_start(monkeypatch, capsys) == ""
    assert asked == [] and _rows(tmp_path) == []


def test_without_a_lane_the_entry_ends_at_once_and_leaves_no_row(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr(hook, "_credentialed_lanes", lambda: iter(()))
    started = time.monotonic()

    assert _profile_start(monkeypatch, capsys) == ""
    assert time.monotonic() - started < 1.0 and _rows(tmp_path) == []


def test_a_count_that_is_no_number_costs_no_row(monkeypatch, tmp_path) -> None:
    hook._log_session_profile("cut", {"shown": 1, "live": "1 x", "unreadable": True}, 12)

    assert _row(tmp_path) == {"outcome": "cut", "shown": "1", "live": "null", "unreadable": "null", "ready_ms": "12"}


@pytest.mark.parametrize(("ended", "kept"), [(False, True), (True, False)])
def test_only_the_end_of_a_session_clears_what_its_start_printed(ended, kept) -> None:
    checkpoint = hook._state_core()
    record = hook._printed_profiles_path(SESSION)
    hook._record_printed_profiles(SESSION, ["lantern"])

    checkpoint._clear_activation_token(hook._hook_home(), hook._hook_client(), SESSION, ended=ended)

    assert record.suffix == checkpoint.ACTIVATION_PRINTED_PROFILES_SUFFIX
    assert record.exists() is kept


def test_the_first_prompt_brings_the_packets_profile_once_more_as_before(monkeypatch, capsys) -> None:
    """The entry stores no continuity token, so it acknowledges nothing for the prompt's own fetch."""
    asked = _service(monkeypatch, profile=_reply(), packet=_short_packet())
    _profile_start(monkeypatch, capsys)

    prompted = _prompt(monkeypatch, capsys)

    assert "continuity" not in asked[-1][1]
    assert GOALS[0] in prompted and "2 of 24" not in prompted


@pytest.mark.parametrize("first", [{"state": "unavailable"}, _refused(503), lambda: 1 / 0])
def test_the_next_prompt_brings_the_profile_that_a_start_missed_and_asks_once(monkeypatch, capsys, tmp_path, first) -> None:
    """Defect: a session that started while the machine was busy worked on without the person's goals."""
    replies = [first, _reply(), _reply()]

    def profile():
        reply = replies.pop(0)
        return reply() if callable(reply) else reply

    asked = _service(monkeypatch, profile=profile, packet=_packet())
    _profile_start(monkeypatch, capsys)

    first_prompt, second_prompt = _prompt(monkeypatch, capsys), _prompt(monkeypatch, capsys)

    assert all(goal in first_prompt for goal in GOALS) and GOALS[5] not in second_prompt
    assert [route for route, _ in asked].count("session_profile") == 2
    assert " owed profile | outcome=complete shown=24 live=24 " in _log_text(tmp_path)
    assert len(_rows(tmp_path)) == 1


def test_the_next_prompt_warns_of_the_access_file_when_the_start_was_missed(monkeypatch, capsys) -> None:
    # Failure caught: a memory without a profile said nothing about its access file when its start ended too early.
    replies = [{"state": "unavailable"}, {"state": "none", "access_warning": "the access file could not be read"}]
    _service(monkeypatch, profile=lambda: replies.pop(0), packet=_packet())
    _profile_start(monkeypatch, capsys)

    assert "the access file could not be read" in _prompt(monkeypatch, capsys)


def test_the_next_prompt_repeats_no_warning_that_the_start_gave(monkeypatch, capsys) -> None:
    _service(monkeypatch, packet=_packet(),
             profile={"state": "unavailable", "access_warning": "the access file could not be read"})

    assert "the access file could not be read" in _profile_start(monkeypatch, capsys)
    assert "the access file could not be read" not in _prompt(monkeypatch, capsys)


def test_a_profile_that_is_missed_twice_costs_no_later_prompt_a_request(monkeypatch, capsys) -> None:
    asked = _service(monkeypatch, profile={"state": "unavailable"}, packet=_packet())
    _profile_start(monkeypatch, capsys)

    said = [_prompt(monkeypatch, capsys) for _ in range(3)]

    assert [route for route, _ in asked].count("session_profile") == 2
    assert not any("could not be read" in text for text in said)


@pytest.mark.parametrize("reply", [_reply(), {"state": "none"}, {"state": "off"}])
def test_a_start_that_was_answered_owes_nothing(monkeypatch, capsys, reply) -> None:
    asked = _service(monkeypatch, profile=reply, packet=_packet())
    _profile_start(monkeypatch, capsys)
    _prompt(monkeypatch, capsys)

    assert [route for route, _ in asked].count("session_profile") == 1


def test_an_old_start_and_a_helper_get_no_late_profile(monkeypatch, capsys) -> None:
    _service(monkeypatch, profile=_reply(), packet=_packet())
    hook._record_printed_profiles(SESSION, [], owed=True)
    event = {"session_id": SESSION, "cwd": "/tmp"}

    assert hook._owed_session_profile({**event, "agent_id": "a1"}, 9000) == ""
    with monkeypatch.context() as switched_off:
        switched_off.setenv("EVERMATTER_RETRIEVE_NUDGE_DISABLE", "1")
        assert hook._owed_session_profile(event, 9000) == ""
    monkeypatch.setattr(hook, "_OWED_PROFILE_MAX_AGE_SECONDS", -1.0)
    assert hook._owed_session_profile(event, 9000) == ""


# --- the text --------------------------------------------------------------------------------------------


def _format(reply: dict, cap: int = hook.HOOK_CONTEXT_MAX_CHARS) -> tuple[str, str, dict, list[str]]:
    return hook._format_session_profile(reply, cap)


def test_the_text_has_no_reference_on_a_line_and_names_the_page_once() -> None:
    text, outcome, _counts, domains = _format(_reply(category_definitions=[{"category": "goal", "definition": "An aim."}]))

    lines = text.splitlines()
    assert lines[0] == "- profiles: The person's goals."
    assert lines[1:25] == [f"- profile Lantern: [goal] {goal}" for goal in GOALS]
    assert text.count(PAGE) == 1 and lines[25].endswith(f"[{PAGE}]")
    assert lines[26] == "- profile definitions: goal: An aim."
    assert " of " not in lines[25] and outcome == "complete" and domains == ["lantern"]


def test_lines_that_the_service_cut_or_could_not_read_are_counted_with_their_page() -> None:
    cut = _format(_reply(_product(GOALS[:10], live=24, omitted=14)))
    broken = _format(_reply(_product(unreadable=2)))
    only_broken = _format(_reply(_product([], unreadable=1)))

    (line,) = (line for line in cut[0].splitlines() if PAGE in line)
    assert "10 of 24 lines are shown" in line and "could not be read" not in line
    assert "24 of 24 lines are shown, 2 could not be read in full" in broken[0]
    assert "0 of 0 lines are shown, 1 could not be read in full" in only_broken[0]
    assert (cut[1], broken[1], only_broken[1]) == ("cut", "cut", "cut")
    assert broken[2] == {"shown": 24, "live": 24, "unreadable": 2}


def test_a_caller_that_gets_no_count_of_unreadable_lines_is_told_of_none() -> None:
    text, outcome, counts, _domains = _format(_reply(_product(unreadable=None)))

    assert "could not be read" not in text and outcome == "complete" and counts["unreadable"] is None


def test_a_named_profile_is_not_shown_and_not_recorded_as_printed() -> None:
    text, outcome, _counts, domains = _format(_reply(_product(), _named("Harbor"), _named("Coast", "parent")))

    for label in ("Harbor", "Coast"):
        (line,) = (line for line in text.splitlines() if label in line)
        assert "read_page" in line and line.endswith(f"[evermatter://memory/{label.lower()}]")
    assert outcome == "complete" and domains == ["lantern"]


@pytest.mark.parametrize("client,letter", [("claude", "é"), ("codex", "é"), ("codex", "a")])
def test_the_clients_cap_cuts_from_the_end_and_counts_what_it_cut(monkeypatch, client, letter) -> None:
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", client)
    first = _product([f"{at:02d} " + letter * 300 for at in range(24)])
    second = {**_product([letter * 300]), "domain": "harbor", "label": "Harbor", "pages": ["evermatter://memory/harbor"]}
    reply = _reply(first, second, category_definitions=[{"category": "goal", "definition": "An aim."}])

    text, outcome, counts, domains = _format(reply, 6000)

    size = len(text.encode("utf-8")) if client == "codex" else len(text)
    assert size <= 6000 and size > 6000 - 700, "within the cap, and not cut further than one line"
    shown = sum(f"] {at:02d} " in text for at in range(24))
    assert 0 < shown < 24 and f"{shown} of 24 lines are shown" in text
    assert outcome == "cut" and counts == {"shown": shown, "live": 24, "unreadable": 0}
    assert domains == ["lantern"] and "An aim." not in text
    (named,) = (line for line in text.splitlines() if "Harbor" in line)
    assert "no line is shown" in named


def test_no_profile_an_unread_one_and_the_switch_each_say_what_they_are(monkeypatch, capsys, tmp_path) -> None:
    replies = iter([{"state": state, "profiles": [], "about": "x"} for state in ("none", "unavailable", "off")])
    _service(monkeypatch, profile=lambda: next(replies))

    none, unread, off = (_profile_start(monkeypatch, capsys) for _ in range(3))

    assert none == f"- profiles: {domain_profiles.SESSION_ABOUT['none']}"
    assert unread == f"- profiles: {domain_profiles.SESSION_ABOUT['unavailable']}"
    assert off == ""
    outcomes = [re.search(r"outcome=(\w+)", row).group(1) for row in _rows(tmp_path)]
    assert outcomes == ["none", "unavailable"], "a profile that is switched off is no start to count"
    assert all("shown=null live=null unreadable=null" in row for row in _rows(tmp_path))
    assert _owed(tmp_path), "only the unread one is asked for again"


# --- the log --------------------------------------------------------------------------------------------


def test_no_row_holds_a_domain_a_label_a_reference_or_a_text(monkeypatch, capsys, tmp_path) -> None:
    replies = iter([_reply(), _reply(_product(GOALS[:3], live=24, omitted=21)), {"state": "none"}])
    _service(monkeypatch, profile=lambda: next(replies))
    for _ in range(3):
        _profile_start(monkeypatch, capsys)

    row = r"[-: 0-9]{19} session profile \| outcome=(complete|cut|none)" \
          r" shown=(\d+|null) live=(\d+|null) unreadable=(\d+|null) ready_ms=\d+"
    assert [re.fullmatch(row, line).group(1) for line in _rows(tmp_path)] == ["complete", "cut", "none"]
    assert native.MAP["items"][0]["title"] not in _log_text(tmp_path)
