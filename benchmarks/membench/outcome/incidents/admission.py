"""The admission record of the replay set: one committed JSON line per admitted case digest.

``admissions.jsonl`` beside the runner holds the proof for each case: its digest over the case,
its seed directories and its file's ``incident`` line; the arms' commits; the client class, the
model and the repeats. The runner refuses a case whose digest has no ``run: admission`` line,
except in an ``--admit`` run, which prints the line for the author to commit. A fix pull request
adds a ``run: fix`` line for the same case, naming the arm without the fix and the fix arm.

A committed line states the outcome, not the measurement: ``--admit`` applies the rules below to
the run's own counts, refuses a run that misses them, and prints a line with no counts. The
counts stay in the run root's results file, which the line's ``results_sha256`` names. An older
line may carry counts; loading still checks them.

The line rules — a case is admitted on the current product, not the version that was live at
the incident. The count rules bind the run that prints the line:

- ``regression``: at least two passes of at least three repeats on the one admitting arm.
- ``open``: at least two failures of at least three repeats on the one admitting arm — a
  known-open incident.
- ``fix``: at least two failures on ``without_fix`` and two passes on ``with_fix``, an
  admission line for the same digest exists, and the line's ``model`` is the admission
  line's model — a fix proves the same failure on the model it happened on.
- ``legacy``: the commit that first added the case; no arm counts, because nobody recorded the
  pre-fix arms of the original cases.

Two or more unknown units make a run inadmissible, and no arm of a line may be dirty.

Loading the record enforces every rule a line can show, so a bad line fails the test suite, not
only the run.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

ADMISSIONS_FILE = Path(__file__).with_name("admissions.jsonl")
KINDS = ("regression", "open", "fix", "legacy")
COUNT_KEYS = ("passed", "failed", "unknown")
#: Keys of the case dict that are resolved at load time and never authored: the seed directories
#: the digest covers file by file instead.
RESOLVED_KEYS = ("seed_dirs", "digest")


def case_digest(case: dict) -> str:
    """The digest the admission record keys on.

    SHA-256 over the canonical JSON (sorted keys, compact separators) of the case with its
    library files resolved and its file's ``incident`` line attached, then over every file of
    every seed directory the case names, in listed order, each as its relative path and bytes.
    Editing one seed file changes the digest of every case that lists its folder.
    """
    canonical = {
        key: value for key, value in case.items() if key not in RESOLVED_KEYS
    }
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    )
    for seed in case.get("seed_dirs", ()):
        for path in sorted(Path(seed).rglob("*")):
            if path.is_file():
                digest.update(path.relative_to(seed).as_posix().encode())
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
    return digest.hexdigest()


def _require(line: dict, condition: bool, problem: str) -> None:
    if not condition:
        raise SystemExit(f"admission line for {line.get('case')!r}: {problem}")


def check_line(line: dict, case_ids: set[str], admitted: dict[str, dict]) -> str | None:
    """Why this candidate line may not be committed; None when it meets its kind's rule.

    ``admitted`` maps each digest the record admits to its admission line, for a ``fix`` line's
    dependency and its model and client match.
    """
    kind = line.get("kind")
    arms = line.get("arms") or {}
    repeats = line.get("repeats") or 0
    # A line without counts is the committed shape: the `--admit` run already applied the count rules.
    counted = any(key in arm for arm in arms.values() for key in COUNT_KEYS)

    if line.get("case") not in case_ids:
        return f"case {line.get('case')!r} is not a loaded case"

    def count(arm: str, key: str) -> int:
        return (arms.get(arm) or {}).get(key) or 0

    if kind in ("regression", "open", "fix"):
        # A dirty arm proves nothing about its commit: no counted arm may be dirty.
        dirty = sorted(name for name, arm in arms.items() if arm.get("dirty"))
        if dirty:
            return f"counted arms {dirty} are dirty"
        murky = sorted(name for name in arms if count(name, "unknown") >= 2)
        if counted and murky:
            return f"arms {murky} have two or more unknowns: they admit nothing"

    if kind in ("regression", "open"):
        # A state line is admitted from three repeats on the one arm that is the current product.
        if len(arms) != 1:
            return f"a {kind} line counts one arm, the current product"
        (name,) = arms
        if repeats < 3:
            return f"repeats {repeats}: a {kind} case needs at least three"
        if not counted:
            return None
        wanted, other = ("passed", "failed") if kind == "regression" else ("failed", "passed")
        got = count(name, wanted)
        if got < 2:
            return f"only {got} {wanted} on {name!r}: a {kind} case needs two of three"
        # With more than three repeats both kinds could reach two: the majority decides.
        if got <= count(name, other):
            return f"{got} {wanted} against {count(name, other)} {other} on {name!r}: too close, rerun"
        return None
    if kind == "fix":
        if repeats < 3:
            return f"repeats {repeats}: a fix line needs at least three"
        if line.get("without_fix") == line.get("with_fix"):
            return "a fix line's without_fix and with_fix arms are the same"
        for flag in ("without_fix", "with_fix"):
            if line.get(flag) not in arms:
                return f"{flag} {line.get(flag)!r} is not among the line's arms"
        if line.get("digest") not in admitted:
            return "a fix line needs an admission line for the same digest"
        # A fix line replays the admitted case: another model or client would prove a different run.
        admission = admitted[line["digest"]]
        for field in ("model", "client"):
            recorded = admission.get(field)
            if recorded is not None and line.get(field) != recorded:
                return f"{field} {line.get(field)!r} differs from the admission line's {field} {recorded!r}"
        if not counted:
            return None
        failed = count(line["without_fix"], "failed")
        passed = count(line["with_fix"], "passed")
        if failed < 2:
            return f"only {failed} failed on {line.get('without_fix')!r}: the fix line needs two of three"
        if passed < 2:
            return f"only {passed} passed on {line.get('with_fix')!r}: the fix line needs two of three"
        return None
    if kind == "legacy":
        return None if line.get("commit") else "a legacy line names the commit that added the case"
    return f"kind {kind!r} is not one of {KINDS}"


def load_admissions(path: Path = ADMISSIONS_FILE, case_ids: set[str] | None = None) -> list[dict]:
    """Every line of the record, validated: a malformed or inadmissible line is refused."""
    lines = []
    if not path.exists():
        return lines
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError as error:
            raise SystemExit(f"{path.name}:{number}: not a JSON object") from error
        _require(
            line,
            isinstance(line, dict)
            and isinstance(line.get("case"), str)
            and isinstance(line.get("digest"), str),
            "a line needs a `case` id and a `digest`",
        )
        _require(line, line.get("run") in ("admission", "fix"), "run is 'admission' or 'fix'")
        # A fix line's evidence rules hang on its kind: a fix run with another kind would skip them.
        _require(
            line,
            (line["run"] == "fix") == (line.get("kind") == "fix"),
            "run 'fix' goes with kind 'fix', and run 'admission' with any other kind",
        )
        lines.append(line)
    # One state or legacy line per digest: a second one would leave the case's current state ambiguous.
    seen: set[str] = set()
    for line in lines:
        if line["run"] == "admission":
            _require(line, line["digest"] not in seen, "a second admission line for the same digest")
            seen.add(line["digest"])
        if line.get("kind") != "legacy":
            _require(
                line,
                bool(line.get("run_id") and line.get("results_sha256")),
                "a measured line names its run id and results SHA-256",
            )
    admitted = {line["digest"]: line for line in lines if line["run"] == "admission"}
    ids = case_ids if case_ids is not None else {line["case"] for line in lines}
    for line in lines:
        problem = check_line(line, ids, admitted)
        _require(line, problem is None, problem or "")
    return lines


def admitted_digests(lines: list[dict]) -> set[str]:
    """The digests the record admits: every ``run: admission`` line's digest."""
    return {line["digest"] for line in lines if line["run"] == "admission"}


def publish(line: dict) -> dict:
    """``line`` as the author commits it: each arm keeps its commit and dirty flag, never its counts.

    Measured run counts stay out of the public record; ``results_sha256`` names the file that holds them.
    """
    arms = {
        name: {key: value for key, value in arm.items() if key not in COUNT_KEYS}
        for name, arm in line["arms"].items()
    }
    return {**line, "arms": arms}


def admit(
    case: dict,
    arms_state: dict[str, dict],
    tally: dict,
    case_ids: set[str],
    admitted: dict[str, dict],
    **fields,
) -> tuple[dict | None, str | None]:
    """The line to commit, or why this run's counts do not admit the case.

    ``fields`` are ``candidate_line``'s keyword arguments. The count rules read the run's own tally.
    """
    measured = candidate_line(case, arms_state, tally, **fields)
    problem = check_line(measured, case_ids, admitted)
    return (None, problem) if problem else (publish(measured), None)


def candidate_line(
    case: dict,
    arms_state: dict[str, dict],
    tally: dict,
    *,
    client: str,
    model: str,
    repeats: int,
    run_id: str,
    results_sha256: str,
    kind: str | None = None,
    run: str = "admission",
    without_fix: str | None = None,
    with_fix: str | None = None,
) -> dict:
    """The measured admission line of this run, counts included, for ``check_line`` to judge.

    ``arms_state`` is the manifest's per-arm ``{commit, dirty}``; ``tally`` maps ``(case id, arm)``
    to a Counter of passed/failed/unknown units.
    """
    line = {
        "case": case["id"],
        "digest": case["digest"],
        "kind": kind,
        "run": run,
        "client": client,
        "model": model,
        "repeats": repeats,
        "arms": {
            name: {
                "commit": state["commit"],
                "dirty": bool(state["dirty"]),
                "passed": tally.get((case["id"], name), {}).get(True, 0),
                "failed": tally.get((case["id"], name), {}).get(False, 0),
                "unknown": tally.get((case["id"], name), {}).get(None, 0),
            }
            for name, state in arms_state.items()
        },
        "run_id": run_id,
        "results_sha256": results_sha256,
        "date": datetime.date.today().isoformat(),
    }
    if without_fix:
        line["without_fix"] = without_fix
    if with_fix:
        line["with_fix"] = with_fix
    return line
