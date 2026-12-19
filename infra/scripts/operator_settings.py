"""How the operator tools read an input that has an `EVERMATTER_` name and an older `EXOMEM_` name.

The rule lives here once, as part of the settings-prefix move in design D3 of
rename-agent-surfaces-to-evermatter. The tool reads `EVERMATTER_X`, else `EXOMEM_X`. When both are
set to different values, it refuses and names both variables without their values. D3 refuses a
conflict in a placement or credential setting. Every input of these tools is one of those: the
platform values, the database, the Substrate to call, the token, the tmpfs for decrypted secrets.
A silent winner could act on the wrong one. The refusal costs the operator one stopped run, fixed
by unsetting one variable.

The tools run without the evermatter package, so this module imports nothing from it.
"""

from __future__ import annotations

from collections.abc import Mapping

NEW_PREFIX = "EVERMATTER_"
OLD_PREFIX = "EXOMEM_"


class SettingConflict(ValueError):
    """The two names of one input hold different values. The message never carries a value."""


def operator_setting_name(env: Mapping[str, str], name: str) -> str | None:
    """The variable that holds the input (`name` first, then its `EXOMEM_` twin), or None when unset.

    An empty value counts as unset, as a GitHub workflow's unset secret does."""

    if not name.startswith(NEW_PREFIX):
        raise ValueError(f"{name} does not start with {NEW_PREFIX}")
    old_name = OLD_PREFIX + name.removeprefix(NEW_PREFIX)
    new_value, old_value = env.get(name, ""), env.get(old_name, "")
    if new_value and old_value and new_value != old_value:
        raise SettingConflict(f"{name} and {old_name} are both set to different values: unset one of them")
    if new_value:
        return name
    return old_name if old_value else None


def operator_setting(env: Mapping[str, str], name: str) -> str:
    """The input's value, or "" when neither name is set."""

    holder = operator_setting_name(env, name)
    return env[holder] if holder else ""
