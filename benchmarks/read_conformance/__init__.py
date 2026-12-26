"""read_conformance: a per-case scoreboard of the Rust read engine against the Python read path.

Python serves each case through the public tool door in process, as the oracle. The engine
`evermatter-read` serves the same case at the same store revision. Each case scores exactly one of
`matched`, `diff:<class>`, `not_served:<op>` or `uncompared:<reason>`, so porting work splits by
diff class. The README says how to run the public half, the private half and the ratchet.

Lives outside `src/` and is never shipped. Importing this package starts nothing: the product
loads only in a fixture child process, after that process has isolated its state.
"""

from __future__ import annotations
