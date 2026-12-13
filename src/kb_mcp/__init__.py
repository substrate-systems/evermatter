"""Deprecated alias package — kb_mcp is now evermatter (it was exomem in between).

`import kb_mcp` (and any `kb_mcp.<submodule>`) resolves to the SAME module
objects as `evermatter.<submodule>` via a meta-path alias, so there is exactly one
copy of module state (caches, locks, sqlite handles) no matter which name a
caller imports. A `__path__`-sharing shim would instead load each submodule a
second time under the old name — two module instances, subtly divergent state.

Update imports to `evermatter`; this shim stays for compatibility.
"""

import warnings

from evermatter._alias import install

warnings.warn(
    "the 'kb_mcp' package was renamed to 'evermatter'; update imports "
    "(kb_mcp remains a compatible alias)",
    DeprecationWarning,
    stacklevel=2,
)
install("kb_mcp")
