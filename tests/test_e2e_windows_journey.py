import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "e2e_windows_journey.py"
SPEC = importlib.util.spec_from_file_location("e2e_windows_journey", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
journey = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(journey)


def test_budget_argument():
    assert journey.parse_args([]).budget_seconds == 300
    assert journey.parse_args(["--budget-seconds", "45"]).budget_seconds == 45


@pytest.mark.parametrize("value", ["0", "-1", "inf"])
def test_invalid_budget_is_rejected(value):
    with pytest.raises(SystemExit) as error:
        journey.parse_args(["--budget-seconds", value])
    assert error.value.code == 2


def test_steps_report_success_and_failure_on_one_line():
    assert journey.step_line("find", 1.25) == "step find: ok 1.25"
    assert journey.step_line("find", 0, error="missing\n  note") == "step find: FAILED missing note"


def test_rollback_error_text_is_preserved_in_full():
    error = "BATCH_ROLLBACK_INCOMPLETE\n" + "detail " * 1000 + "\nlast detail"
    assert journey.step_line("save", 0, error=error) == f"step save: FAILED {error}"


def test_a_command_timeout_keeps_the_end_of_its_output():
    error = subprocess.TimeoutExpired(["evermatter", "setup"], 30, b"early " * 1000, b"last line")
    line = journey.step_line("setup", 0, error=journey._failure_text(error))
    assert line.startswith("step setup: FAILED timed out after 30 s: ...")
    assert line.endswith("last line")


def test_a_failed_step_also_reports_a_failed_clean_up():
    error = BaseExceptionGroup("session", [TimeoutError("the save timed out")])
    error.add_note("Server cleanup: the server had to be killed")
    assert journey._failure_text(error).splitlines() == [
        "the save timed out", "Server cleanup: the server had to be killed",
    ]


def test_the_server_starts_from_what_setup_prints():
    printed = 'add this:\n{\n  "mcpServers": {\n    "evermatter": {"command": "e", "args": ["-x"], "env": {}}\n  }\n}\ndone'
    assert journey.printed_client_entry(printed.replace("\n", "\r\n")) == {"command": "e", "args": ["-x"], "env": {}}
    with pytest.raises(RuntimeError, match="no client configuration"):
        journey.printed_client_entry("[failed: route]")


def test_one_call_never_takes_the_whole_budget():
    assert journey.Journey(420).call_limit() == journey.CALL_SECONDS
    assert journey.Journey(30).call_limit() <= 30


@pytest.mark.parametrize(
    ("platform", "parts"),
    [("win32", ("Scripts", "evermatter.exe")), ("linux", ("bin", "evermatter"))],
)
def test_installed_executable_uses_platform_bin_directory(platform, parts):
    venv = Path("fresh environment")
    assert journey.installed_executable(venv, platform) == venv.joinpath(*parts)
