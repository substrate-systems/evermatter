"""infra/scripts/operator_settings.py: the one rule for an operator input that has two names."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("operator_settings", ROOT / "infra/scripts/operator_settings.py")
assert spec and spec.loader
operator_settings = importlib.util.module_from_spec(spec)
sys.modules["operator_settings"] = operator_settings
spec.loader.exec_module(operator_settings)

NAME = "EVERMATTER_UPGRADE_DIR"
EARLIER = "EXOMEM_UPGRADE_DIR"


def test_the_new_name_is_read() -> None:
    assert operator_settings.operator_setting({NAME: "/private/new"}, NAME) == "/private/new"
    assert operator_settings.operator_setting_name({NAME: "/private/new"}, NAME) == NAME


def test_the_earlier_name_is_read_when_the_new_one_is_unset_or_empty() -> None:
    for env in ({EARLIER: "/private/old"}, {NAME: "", EARLIER: "/private/old"}):
        assert operator_settings.operator_setting(env, NAME) == "/private/old"
        assert operator_settings.operator_setting_name(env, NAME) == EARLIER


def test_neither_name_set_reads_as_empty() -> None:
    assert operator_settings.operator_setting({}, NAME) == ""
    assert operator_settings.operator_setting_name({}, NAME) is None


def test_the_same_value_under_both_names_is_not_a_conflict() -> None:
    assert operator_settings.operator_setting({NAME: "/private/dir", EARLIER: "/private/dir"}, NAME) == "/private/dir"


def test_two_different_values_are_refused_and_the_message_names_both_variables_without_a_value() -> None:
    with pytest.raises(operator_settings.SettingConflict) as refused:
        operator_settings.operator_setting({NAME: "/private/new", EARLIER: "/private/old"}, NAME)

    assert NAME in str(refused.value) and EARLIER in str(refused.value)
    assert "/private" not in str(refused.value)
