"""`python -m write_conformance` runs the oracle; `python -m write_conformance child` is one twin of it."""

import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        from .child import main
    else:
        from .cli import main
    raise SystemExit(main(sys.argv[2:] if sys.argv[1:2] == ["child"] else sys.argv[1:]))
