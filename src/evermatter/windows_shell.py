"""Shared conservative quoting for native Windows command lines."""
from __future__ import annotations

import re


def quote_windows_cmd(value: str) -> str:
    # cmd expands percent/exclamation even inside quotes. Native Windows filenames
    # cannot contain quotes or line breaks; never interpolate them.
    if any(char in value for char in '\x00\r\n"%!'):
        raise ValueError("value cannot be represented safely by Windows cmd")
    return '"' + re.sub(r"(\\+)$", r"\1\1", value) + '"'
