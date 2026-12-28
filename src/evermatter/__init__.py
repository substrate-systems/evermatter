"""Evermatter — local knowledge substrate for owned markdown/Obsidian vaults.

Formerly published under the working name kb-mcp; ``import kb_mcp`` remains a
supported alias (see the kb_mcp shim package) and legacy ``KB_MCP_*`` env vars
are honored via promotion below.
"""

# Promotion MUST run before any module-level or call-time env read in this
# package can observe a miss — keep it the first statement of the package.
from .env_compat import promote_legacy as _promote_legacy
from .env_compat import refuse_program_entry_conflicts as _refuse_program_entry_conflicts

_promote_legacy()
_refuse_program_entry_conflicts()

# Every entry point imports this package first, so this runs before any program lookup.
from . import program_lookup as _program_lookup  # noqa: E402

_program_lookup.leave_out_working_directory()

# The stored sign-ins are read through `caio`, which reads this name once, when it is imported. Its default on Linux keeps a
# kernel thread spinning for 100 ms after every read. The "thread" way uses ordinary threads and is macOS's default already.
# A value that the operator set stays; an empty one counts as none, as it does for `caio`.
import os as _os  # noqa: E402
import sys as _sys  # noqa: E402

if _sys.platform == "linux" and not _os.environ.get("CAIO_IMPL"):
    _os.environ["CAIO_IMPL"] = "thread"

__version__ = "0.264.0"  # x-release-please-version
