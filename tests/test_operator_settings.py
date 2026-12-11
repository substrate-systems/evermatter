"""infra/scripts/operator_settings.py: the one rule for an operator input that has two names."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("operator_settings", ROOT / "infra/scripts/operator_settings.py")
assert spec and spec.loader
operator_settings = importlib.util.module_from_spec(spec)
sys.modules["operator_settings"] = operator_settings
spec.loader.exec_module(operator_settings)

NAME = "EVERMATTER_UPGRADE_DIR"
EARLIER = "EXOMEM_UPGRADE_DIR"


# The tool tests cover the new name, the earlier name and a conflict. These cases are the helper's own edges.


def test_an_empty_new_name_falls_back_to_the_earlier_name() -> None:
    """A GitHub workflow sets an unset secret to an empty string, which must not hide the earlier name."""
    env = {NAME: "", EARLIER: "/private/old"}

    assert operator_settings.operator_setting(env, NAME) == "/private/old"
    assert operator_settings.operator_setting_name(env, NAME) == EARLIER


def test_the_same_value_under_both_names_is_not_a_conflict() -> None:
    assert operator_settings.operator_setting({NAME: "/private/dir", EARLIER: "/private/dir"}, NAME) == "/private/dir"
