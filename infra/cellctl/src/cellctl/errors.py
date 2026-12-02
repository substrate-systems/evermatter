"""cellctl's error descriptions for logs: the key custodian package's rule, naming cellctl's own frames."""

from __future__ import annotations

from pathlib import Path

from keycustodian.errors import describe_error as _describe_error

_PACKAGE_DIR = Path(__file__).parent


def describe_error(error: BaseException) -> str:
    """`keycustodian.errors.describe_error`, with the cellctl frames around the failed call named."""

    return _describe_error(error, package_dir=_PACKAGE_DIR)
