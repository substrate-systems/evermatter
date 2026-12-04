"""Keep delayed stack dumps from interfering with specific long tests."""

import faulthandler
import sys


def cancel_cpython311_timed_dump() -> None:
    """Cancel pytest's delayed stack dump while leaving pytest-timeout active."""
    # CPython 3.11 can crash while the delayed dump walks live frames (cpython#140815).
    if sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 11):
        faulthandler.cancel_dump_traceback_later()
