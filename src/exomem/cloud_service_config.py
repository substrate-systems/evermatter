"""Settings of the protected cloud services, read from the environment at start.

A missing or malformed setting stops the process: a wrong trust anchor is a wrong state, not a transient one.
"""

from __future__ import annotations

from collections.abc import Mapping


class ServiceConfigError(ValueError):
    """A setting is missing or malformed. The message names the setting, never its value."""


def setting(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    if not value:
        raise ServiceConfigError(f"{name} is not set")
    return value


def port(env: Mapping[str, str], name: str) -> int:
    value = setting(env, name)
    if not (value.isascii() and value.isdecimal() and 0 < int(value) < 65536):
        raise ServiceConfigError(f"{name} is not a port")
    return int(value)
