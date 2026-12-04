"""Run as ``PYTHONPATH=benchmarks python -m recall_parity <command>``."""

from __future__ import annotations

import sys

if __name__ == "__main__":
    arguments = sys.argv[1:]
    if arguments and arguments[0].startswith("reach-"):
        # `cli` imports the product through `capture`. The reach capture isolates the environment
        # first, so its commands start here, where no product module has loaded yet.
        from .reach import main
    else:
        from .cli import main
    sys.exit(main(arguments))
