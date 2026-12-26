"""Load replay adaptations before the isolated Python entry point."""

import os
import sys

sys.dont_write_bytecode = True

try:
    import replay_copy
    from diagnostics import milestone

    assert replay_copy.INSTALLED
    milestone(f"python_{os.getpid()}", "replay_patch_ready")
except Exception as error:
    print(f"ReplayPatchFailed {type(error).__name__}", file=sys.stderr, flush=True)
    os._exit(78)
