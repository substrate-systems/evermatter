"""Each reading mode has its place in `test_every_reading_mode_and_a_closed_folder.py`, which asks it about closed folders.

That module is slow, and a pull request runs it only when it changes it. This check is quick and runs on every one.
"""

from __future__ import annotations

import test_every_reading_mode_and_a_closed_folder as asked


def test_each_reading_mode_is_named_where_it_is_asked_about_closed_folders() -> None:
    modes = set(asked._modes())
    named = {*asked.QUESTIONS, *asked.UNMOVED, *asked.PLAIN}
    where = "tests/test_every_reading_mode_and_a_closed_folder.py"
    assert not (new := modes - named - set(asked.UNMOVED_IN_A_STORE)), f"add to QUESTIONS, PLAIN or UNMOVED in {where}: {sorted(new)}"
    assert not (gone := named - modes), f"no such reading mode, remove from {where}: {sorted(gone)}"
