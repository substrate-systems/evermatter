"""What Python tells the read engine for a lookup of a web address or of a file."""

from __future__ import annotations

import re

from evermatter import reserved_paths


def test_a_reserved_file_name_has_a_dot_in_front_or_the_end_that_the_engine_is_told():
    """A new reserved name without either would let the engine offer a file that Python opens for nobody."""
    ends = re.escape(re.escape(reserved_paths.RELATIONS_FILE_SUFFIX))
    for descriptor in reserved_paths._REGISTRY:  # noqa: SLF001
        for pattern in (*descriptor.leaf_patterns, *descriptor.component_tree_patterns):
            assert re.match(r"\^?\\\.", pattern.pattern) or re.search(f"{ends}$", pattern.pattern), pattern
