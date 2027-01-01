"""The tests that ask the whole command list, run for every pull request.

A new command, or an argument that a command stops requiring, breaks these tests however small the
change is. Their own modules are too slow to run for each pull request, so without this module the
merge queue finds the failure and tests every other pull request of that batch again.

Import a test here when it reads the whole command list and is cheap. It stays in its own module, where
its argument lists are. `test_every_read_leaves_out_a_replaced_source.py` calls every read operation and
is too slow for this list, so give a new reading command its arguments there too.
"""

from test_graph_value_benchmark import test_exomem_generated_registry_is_fully_classified  # noqa: F401
from test_no_answer_confirms_a_guess import test_every_reading_command_is_asked_or_says_why_not  # noqa: F401
from test_vault_store_read_surface import test_every_registered_read_invocation_has_a_read_only_sample  # noqa: F401
from test_working_set_heat import test_every_product_write_command_commits_under_a_trace  # noqa: F401
