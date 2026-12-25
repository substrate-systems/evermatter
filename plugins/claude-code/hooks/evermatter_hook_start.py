"""Start a hook module from the code Python compiled for it earlier.

Python keeps compiled code for a module it loads, never for the script it starts, so a hook started
directly is compiled again every time. The wrappers start this small file, which loads the module named by
its first argument and calls that module's `main` with the other arguments. Where the folder is read-only,
Python compiles the module on each start, as it did before. A failure ends with exit code 0 and nothing on
standard output: a hook must never break the session. Its traceback goes to standard error.

Standard library only. The heavier imports wait until a call needs them.
"""

import os
import sys

_RETRIEVE = "evermatter_retrieve_nudge"
_MODULES = (
    _RETRIEVE, "evermatter_capture_nudge", "evermatter_continuation_checkpoint", "evermatter_tool_result", "evermatter_antigravity",
)


def _is_lane_switch(args: list[str]) -> bool:
    """Whether this is a repository-switch call made by a subagent, which the retrieve hook answers with nothing.

    Mirrors the `agent_id` test in its `_repository_switch_context`. The hook decides every other case itself,
    a payload that cannot be read and another mode flag beside this one included, from the same standard input.
    """
    if [arg for arg in args if arg.startswith(("--r", "--s"))] != ["--repository-switch"]:
        return False
    import io
    import json

    stdin = sys.stdin
    raw = stdin.buffer.read()

    def replay() -> io.TextIOWrapper:
        return io.TextIOWrapper(io.BytesIO(raw), encoding=stdin.encoding, errors=stdin.errors)

    sys.stdin = replay()
    try:
        data = json.loads(replay().read())
    except Exception:  # noqa: BLE001 - the hook judges a broken payload
        return False
    return isinstance(data, dict) and data.get("agent_id") is not None


def main(argv: list[str]) -> int:
    try:
        name, args = "".join(argv[:1]), argv[1:]
        if name not in _MODULES or (name == _RETRIEVE and _is_lane_switch(args)):
            return 0
        import importlib.util

        # Loaded by path, so neither the working folder nor PYTHONSAFEPATH decides which file runs.
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{name}.py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        sys.argv = [path, *args]
        spec.loader.exec_module(module)
        return module.main(args)
    except BaseException:  # noqa: BLE001 - a hook must never break the session
        import traceback

        traceback.print_exc()  # standard error only: the session never sees it, a person who debugs does
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
