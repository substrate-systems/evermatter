"""Compatibility alias package: `exomem` is now `evermatter`.

`import exomem` (and any `exomem.<submodule>`) resolves to the SAME module objects as
`evermatter.<submodule>` through a meta-path alias, so there is exactly one copy of module state
(caches, locks, sqlite handles) no matter which name a caller imports. `python -m exomem` and
`python -m exomem.<module>` run the same code as the new names, so an installed service unit keeps
working until it is reinstalled. The deprecation notice goes to the log: standard output belongs
to the caller, and a hook that reads it would take the notice for data.

Update imports and commands to `evermatter`; this alias stays for compatibility.
"""

import logging

from evermatter._alias import install

install("exomem")

# The notice is a log record at DEBUG, not a warning or a print: a hook's stdout carries data, and a
# NullHandler keeps an application that never configured logging from getting the line on stderr.
# It stays DEBUG until the flip release: this release still starts its own units through `exomem`,
# so a WARNING telling operators to update their commands would be wrong.
_log = logging.getLogger("evermatter.alias")
_log.addHandler(logging.NullHandler())
_log.debug(
    "the 'exomem' import package was renamed to 'evermatter'; update imports and `python -m` "
    "commands (exomem remains a compatible alias)"
)
