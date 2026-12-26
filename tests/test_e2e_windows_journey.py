import importlib.util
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


@pytest.mark.parametrize(
    ("platform", "parts"),
    [("win32", ("Scripts", "evermatter.exe")), ("linux", ("bin", "evermatter"))],
)
def test_installed_executable_uses_platform_bin_directory(platform, parts):
    venv = Path("fresh environment")
    assert journey.installed_executable(venv, platform) == venv.joinpath(*parts)
