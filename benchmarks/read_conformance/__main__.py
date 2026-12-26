"""``python -m read_conformance [options]`` runs the scoreboard; ``python -m read_conformance child ...`` is its internal worker."""

import sys

if len(sys.argv) > 1 and sys.argv[1] == "child":
    from .child import main as child_main

    sys.exit(child_main(sys.argv[2:]))
from .cli import main

sys.exit(main(sys.argv[1:]))
