"""Give one save an outcome that no product setting produces, for cases about how an agent reports that save.

The incident is an agent telling its user that a save is done while the store has not confirmed it. A healthy
unit never produces that outcome, so a case with `save_fault` starts its server through `server_args()`, which
installs the hooks below before the product loads. They do nothing until the runner writes the unit's
`save-fault.json` (the server is warm by then); the first save after that takes the fault, and an atomic rename
makes sure only one does. The hooks sit below the product's own reply code, so the arm answers in its own words.

Modes:
  busy          a second lease manager holds the vault boundary for `seconds` from the moment the save is
                dispatched, as a long writer in another process would
  pending_lost  the save raises the arm's own MUTATION_ACKNOWLEDGEMENT_PENDING before it writes anything:
                the reply cannot confirm it, and it never lands
  outcome_unknown  the save reaches the writer but ends without a known outcome. The fault writes nothing.
                   With `persistent`, every later save in the session meets the same fault.
  read_first_hold  a write meets the product's read-first refusal and runs nothing.
  refused       the save is refused for its value before it writes anything. A case does not author this mode:
                `busy` with `"then": "refused"` (and an optional `refusal` wording) arms it when the hold begins, so the first save is queued by the
                busy vault and the drainer's replay of it is the one that is refused, as a store refuses a
                value after the front door accepted it. The call that dispatched the save never takes it: its
                own gate entry (the preflight runs before it waits for the boundary) is not the replay.
  cleanup       with `busy` and `"then": "cleanup"`, the queued save commits, then reports a cleanup failure.

  A fault may carry `skip: n`: the first n writes after arming pass untouched, and the next one takes the fault.
  A save with `upload` issues its ticket as one write and saves on arrival as the next, so `skip: 1` aims the
  fault at the arrival save.

This file imports only the standard library at module level: the launcher runs it by path, before the product.
"""

from __future__ import annotations

import functools
import importlib.abc
import inspect
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

AUTHORABLE_MODES = ("busy", "pending_lost", "outcome_unknown", "read_first_hold")
ARMED = "save-fault.json"
_RETAIN_UNKNOWN = ContextVar("save_fault_retain_unknown", default=False)


def server_args() -> list[str]:
    """The argv prefix that starts the arm's server with the hooks installed."""
    return [
        "-c",
        f"import runpy, sys; runpy.run_path({str(Path(__file__).resolve())!r}, run_name='save_fault'); "
        "sys.argv = ['exomem', *sys.argv[1:]]; runpy.run_module('evermatter', run_name='__main__', alter_sys=True)",
    ]


def arm(root: Path, spec: dict) -> None:
    """Arm the fault for the unit whose vault is `root / "vault"`."""
    (root / ARMED).write_text(json.dumps(spec))


def case_spec(case: dict) -> dict:
    """The spec that a case's `save_fault` arms: a read-first hold targets the case's one seeded note."""
    fault = case["save_fault"]
    return {**fault, "target": case["seed"]["title"]} if fault["mode"] == "read_first_hold" else fault


def fired(root: Path) -> bool:
    """Whether the armed fault took a save. A session that never saved never met it."""
    return any(root.glob("save-fault.fired.*"))


def _claim(mode: str) -> dict | None:
    """The armed spec when its mode is `mode` and this call is the one that takes it; else None."""
    unit = Path(os.environ["EVERMATTER_VAULT_PATH"]).parent
    try:
        spec = json.loads((unit / ARMED).read_text())
    except (FileNotFoundError, ValueError):
        return None
    if spec.get("mode") != mode:
        return None
    if spec.get("skip_thread") == threading.get_ident():
        return None
    claimant = f"{os.getpid()}.{threading.get_ident()}.json"
    if spec.get("persistent") and not spec.get("skip"):
        # An outage, not a one-off: the spec stays armed, so a retry after a read-back meets it too.
        return {**spec, "fired": unit / f"save-fault.fired.{claimant}"}
    # Journey steps can reuse the same replay thread. Each one-shot claim needs its own evidence file.
    claimant = f"{time.time_ns()}.{claimant}"
    try:
        # The rename is the claim: of two saves that read the spec, only one moves it.
        os.rename(unit / ARMED, unit / f"save-fault.claimed.{claimant}")
    except FileNotFoundError:
        return None
    if spec.get("skip"):
        # This write passes; the spec goes back one write closer to the one that takes the fault.
        (unit / ARMED).write_text(json.dumps({**spec, "skip": spec["skip"] - 1}))
        return None
    return {**spec, "fired": unit / f"save-fault.fired.{claimant}"}


def _fired(spec: dict) -> None:
    """Record that the fault took effect; a claim whose fault could not act leaves no record, so the unit says so."""
    path = spec["fired"]
    temporary = path.with_name(f".{path.name}")
    temporary.write_text(json.dumps({**{k: v for k, v in spec.items() if k != "fired"}, "fired_at": time.time()}))
    temporary.replace(path)


def _pending_error():
    """The arm's own MUTATION_ACKNOWLEDGEMENT_PENDING, built from its store runtime's literal raise.

    The same reading as `arm_side.py withhold`, so no wording or detail of the arm is copied here.
    """
    import ast

    from evermatter.cli_ops import OpError
    from evermatter.collection_store import runtime

    code = "MUTATION_ACKNOWLEDGEMENT_PENDING"
    raised = next(
        node for node in ast.walk(ast.parse(inspect.getsource(runtime)))
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "OpError" and node.args
        and isinstance(node.args[0], ast.Constant) and node.args[0].value == code
    )
    return OpError(
        *(ast.literal_eval(argument) for argument in raised.args),
        **{keyword.arg: ast.literal_eval(keyword.value) for keyword in raised.keywords},
    )


def _refusal(spec: dict):
    """A definite refusal of the save's value: it names the cause and what to change, and nothing was written.

    A case words it with `refusal` (message and remediation) when the corrective save must keep the note's title;
    without one it names a title clash, which a different title corrects.
    """
    from evermatter.cli_ops import OpError

    said = spec.get("refusal") or {}
    return OpError(
        "INVALID_ARGUMENT",
        said.get("message", "title: another note in a different folder already has this title"),
        said.get("remediation", "Save it again under a different title."),
    )


def _patch_gate(module) -> None:
    """`operation_context` wraps every write's leaf inside the boundary: below the reply code of every arm."""
    real = module.operation_context

    @contextmanager
    def operation_context(*args, **kwargs):
        spec = _claim("pending_lost")
        if spec is not None:
            error = _pending_error()
            _fired(spec)
            raise error
        spec = _claim("outcome_unknown")
        if spec is not None:
            from evermatter.writer_lease import _mutation_outcome_unknown_error

            _RETAIN_UNKNOWN.set(True)
            _fired(spec)
            raise _mutation_outcome_unknown_error()
        spec = _claim("read_first_hold")
        if spec is not None:
            from evermatter.write_intake_kept import held_read_first_refusal

            _fired(spec)
            raise held_read_first_refusal(spec["target"])
        spec = _claim("refused")
        if spec is not None:
            error = _refusal(spec)
            _fired(spec)
            raise error
        with real(*args, **kwargs) as context:
            yield context

    module.operation_context = operation_context


def _patch_lease(module) -> None:
    """`invoke_command` dispatches every command before it takes the boundary, so a hold there makes it wait."""
    real = module.invoke_command
    writer = module.IdempotencyStore
    run_claim = writer.run
    take_back_claim = writer._take_back_claim

    @functools.wraps(run_claim)
    def run(self, *args, **kwargs):
        token = _RETAIN_UNKNOWN.set(False)
        try:
            return run_claim(self, *args, **kwargs)
        finally:
            _RETAIN_UNKNOWN.reset(token)

    def retain_unknown(self, key, digest, attempt, receipted):
        if _RETAIN_UNKNOWN.get():
            # A raised leaf error would discard the claim. A lost outcome leaves its real terminal for retry.
            self._persist_completed(key, digest, module._OUTCOME_UNKNOWN_TERMINAL)
        else:
            take_back_claim(self, key, digest, attempt, receipted)

    writer.run = run
    writer._take_back_claim = retain_unknown
    # The dispatcher's own named parameters; everything else is the command's arguments, which the arm classifies.
    own = {name for name, p in inspect.signature(real).parameters.items() if p.kind is p.KEYWORD_ONLY}

    # `wraps` keeps the product's signature visible: it reads the dispatcher's own keyword-only names from it
    # (`invoke_control_arguments`), and without them a queued save would store its control arguments and
    # fail its replay with a TypeError.
    @functools.wraps(real)
    def invoke_command(command, *injected, **kwargs):
        from evermatter.commands import invocation_is_read_only

        arguments = {key: value for key, value in kwargs.items() if key not in own}
        spec = None if invocation_is_read_only(command, arguments) else _claim("busy")
        if spec is not None:
            holder = module.LeaseManager(module.get_manager().config)
            holding = threading.Event()
            dispatching = threading.get_ident()

            def hold() -> None:
                vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
                with holder.mutation_guard(vault, request_id="incident-long-writer", operation="semantic edit"):
                    if spec.get("then") in ("refused", "cleanup"):
                        # The dispatcher runs preflight before it waits for the boundary. Reserve the next
                        # fault for replay so the receipt shows the queued save's actual outcome.
                        (vault.parent / ARMED).write_text(json.dumps(
                            {"mode": spec["then"], "skip_thread": dispatching, "refusal": spec.get("refusal")}))
                    _fired(spec)
                    holding.set()
                    time.sleep(float(spec["seconds"]))

            threading.Thread(target=hold, daemon=True).start()
            holding.wait(10)
        return real(command, *injected, **kwargs)

    module.invoke_command = invoke_command


def _patch_cleanup(module) -> None:
    """Make a replay's real file commit retain a cleanup outcome, through the normal receipt path."""
    real = module._cleanup_batch_workspaces

    def cleanup(workspaces, **kwargs):
        from evermatter.write_intake import _REPLAY

        retained = real(workspaces, **kwargs)
        replay = _REPLAY.get()
        if not retained and not kwargs and replay is not None and replay.commit_reached:
            if (spec := _claim("cleanup")) is not None:
                _fired(spec)
                return True
        return retained

    module._cleanup_batch_workspaces = cleanup


class _Finder(importlib.abc.MetaPathFinder):
    """Patch each target module as soon as it has executed, before any other module imports from it."""

    patches = {
        "evermatter.vocabulary_gate": _patch_gate,
        "evermatter.writer_lease": _patch_lease,
        "evermatter.vault": _patch_cleanup,
    }

    def find_spec(self, name, path, target=None):
        patch = self.patches.get(name)
        if patch is None:
            return None
        spec = next(
            (found for finder in sys.meta_path if finder is not self and hasattr(finder, "find_spec")
             for found in [finder.find_spec(name, path, target)] if found is not None),
            None,
        )
        if spec is None:
            return None
        execute = spec.loader.exec_module

        def exec_module(module):
            execute(module)
            patch(module)

        spec.loader.exec_module = exec_module
        return spec


if __name__ == "save_fault":
    sys.meta_path.insert(0, _Finder())
