"""The vault suite's inputs: its private configuration, its cases, its arms and the impact selection.

The cases and the frozen vault are private, so none of them lives in this repository. A JSON
configuration names them (``EVERMATTER_OUTCOME_VAULT_CONFIG``, by default ``cases/vault.json`` under the run
root)::

    {
      "inputs": {"snapshot": {"vault": "<dir>", "snapshot_sha256": "<reach.snapshot_digest>",
                              "records": "<sqlite>", "embedding_seed": "<dir>"}},
      "case_files": ["<cases.json>", ...],
      "heldout": ["<sealed case file>", ...],
      "impact": [{"file": "<capture file of per-reference rows>", "arm": "<key in that file>"}, ...],
      "builds": {"subject-pages": "<digest of a finished pages build>"}
    }

``builds`` is optional. It names frozen inputs built once beside the suite's runs; an arm whose row in the
arms table carries ``build`` refuses to prepare until the matching digest is set here.

``heldout`` lists sealed case files by path. Loading refuses a case file on that list unless the call is a
decision run, and never reads a listed file otherwise.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..workspace import RUN_ROOT

CONFIG_ENV = "EVERMATTER_OUTCOME_VAULT_CONFIG"
ARMS_FILE = Path(__file__).with_name("arms.json")
INPUT_KEYS = ("vault", "snapshot_sha256", "records", "embedding_seed")
CASE_KEYS = ("id", "turn", "as_of", "answer_facts", "decisive_refs", "ambiguous")
#: The agent surfaces the runner implements: the plugin with its hooks and instructions, and bare MCP as an ablation.
SURFACES = ("shipped", "mcp")
#: The impact group of a case whose every decisive reference an earlier capture served.
SERVED_GROUP = "served in an earlier capture"


class SuiteError(SystemExit):
    """The configuration, a case file or the arms table cannot be used as written."""


def config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV) or RUN_ROOT / "cases" / "vault.json")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class Suite:
    path: Path
    inputs: dict[str, dict[str, str]]
    cases: list[dict]
    #: The SHA-256 of the configuration and of every file it names, other than the frozen inputs.
    digests: dict[str, str] = field(default_factory=dict)
    impact: list[dict] = field(default_factory=list)
    #: Frozen inputs built once outside any run, by build name: currently only ``subject-pages``.
    builds: dict[str, str] = field(default_factory=dict)


def _case_problem(case: object) -> str | None:
    if not isinstance(case, dict):
        return "is not an object"
    missing = [key for key in CASE_KEYS if key not in case]
    if missing:
        return f"lacks {', '.join(missing)}"
    if not isinstance(case["ambiguous"], bool):
        return "has an ambiguous flag that is not true or false"
    facts = case["answer_facts"]
    if not case["ambiguous"] and (
        not isinstance(facts, list)
        or not facts
        or not all(isinstance(f, dict) and isinstance(f.get("fact"), str) for f in facts)
    ):
        return "has no answer facts with a fact text each"
    return None


def _config(path: Path | None = None) -> tuple[Path, dict]:
    path = path or config_path()
    if not path.is_file():
        raise SuiteError(
            f"no vault-suite configuration at {path}; set {CONFIG_ENV} to the private file"
        )
    return path, json.loads(path.read_text(encoding="utf-8"))


def _checked_inputs(config: dict) -> dict[str, dict[str, str]]:
    inputs = config.get("inputs") or {}
    for name, entry in inputs.items():
        missing = [key for key in INPUT_KEYS if not entry.get(key)]
        if missing:
            raise SuiteError(f"inputs {name!r} lacks {', '.join(missing)}")
    return inputs


def load_inputs(path: Path | None = None) -> tuple[Path, dict[str, dict[str, str]]]:
    """Read only the configuration's input entries: never open, digest or even name a case file."""
    _path, config = _config(path)
    return _path, _checked_inputs(config)


def load(path: Path | None = None, *, decision_run: bool = False) -> Suite:
    """Read and check the configuration and every case it names; refuse a held-out case file outside a decision run."""
    path, config = _config(path)
    inputs = _checked_inputs(config)
    digests = {"config": _digest(path)}
    # Compared by resolved path alone, so a sealed file is never opened to be recognised.
    heldout = {Path(name).resolve() for name in config.get("heldout") or []}
    cases: list[dict] = []
    seen: set[str] = set()
    for name in config.get("case_files") or []:
        case_file = Path(name)
        if case_file.resolve() in heldout and not decision_run:
            raise SuiteError(
                f"{case_file.name} is a held-out case file; only a decision run (--decision-run) reads it"
            )
        digests[case_file.name] = _digest(case_file)
        for case in json.loads(case_file.read_text(encoding="utf-8")):
            if problem := _case_problem(case):
                raise SuiteError(f"a case in {case_file.name} {problem}")
            if case["id"] in seen:
                raise SuiteError(f"case {case['id']} appears twice")
            seen.add(case["id"])
            cases.append(case)
    if not cases:
        raise SuiteError(f"{path} names no case file with cases")
    impact = config.get("impact") or []
    for entry in impact:
        digests[f"impact:{Path(entry['file']).name}:{entry['arm']}"] = _digest(Path(entry["file"]))
    builds = config.get("builds") or {}
    if not isinstance(builds, dict) or not all(
        isinstance(name, str) and isinstance(digest, str) for name, digest in builds.items()
    ):
        raise SuiteError("the configuration's builds object must map build names to digest strings")
    return Suite(path, inputs, cases, digests, impact, builds)


def input_digests(suite: Suite, names: set[str]) -> dict[str, dict[str, str]]:
    """The SHA-256 of each named input's Records store and semantic-index seed, so a run's calls share them.

    The vault is checked against its configured digest when an arm prepares its copy.
    """
    out = {}
    for name in sorted(names):
        entry = suite.inputs[name]
        seed = hashlib.sha256()
        for file in sorted(p for p in Path(entry["embedding_seed"]).rglob("*") if p.is_file()):
            seed.update(file.relative_to(entry["embedding_seed"]).as_posix().encode() + b"\0")
            with file.open("rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    seed.update(block)
        out[name] = {
            "records": _digest(Path(entry["records"])),
            "embedding_seed": seed.hexdigest(),
            "snapshot_sha256": entry["snapshot_sha256"],
        }
    return out


def arms(codes: list[str] | None, suite: Suite) -> list[dict]:
    """The arms table rows to run, in the table's order; every row names inputs the configuration holds."""
    table = json.loads(ARMS_FILE.read_text(encoding="utf-8"))
    known = [row["code"] for row in table]
    unknown = sorted(set(codes or []) - set(known))
    if unknown:
        raise SuiteError(f"no arm {', '.join(unknown)}; the arms table holds {', '.join(known)}")
    chosen = [row for row in table if not codes or row["code"] in codes]
    for row in chosen:
        if row["inputs"] not in suite.inputs:
            raise SuiteError(
                f"arm {row['code']} serves inputs {row['inputs']!r}, which the configuration lacks"
            )
        if row.get("surface") not in SURFACES:
            raise SuiteError(
                f"arm {row['code']} names surface {row.get('surface')!r}; the suite plays {' or '.join(SURFACES)}"
            )
        if row.get("build"):
            from .pages import BUILD_SUBJECT_PAGES

            if row["build"] != BUILD_SUBJECT_PAGES:
                raise SuiteError(
                    f"arm {row['code']} names build {row['build']!r}; the suite builds {BUILD_SUBJECT_PAGES}"
                )
    return chosen


def select(
    suite: Suite, captures: dict[str, list[dict]] | None = None
) -> tuple[list[dict], list[dict], list[dict]]:
    """Sort the cases by what the earlier captures served: ``(selected, served, excluded)``.

    A decisive reference counts as served when an earlier capture's recall packet served it (``A``) or its
    search found it (``found``), in any capture the configuration names. A case is selected when at least one
    of its decisive references was served by neither. A case whose every decisive reference was served is in
    the served group, with its reason: a single-arm run leaves it out, and a comparative run plays and
    reports it as its own group. A case whose key is ambiguous is undecided and never run; a case that no
    capture holds, or whose captured references differ from its own, is unknown and not run. ``captures``
    (per-reference rows by case) defaults to reading the configured files.
    """
    if captures is None:
        captures = defaultdict(list)
        for entry in suite.impact:
            for row in json.loads(Path(entry["file"]).read_text(encoding="utf-8"))[entry["arm"]]:
                captures[row["case"]].append(row)
    selected, served_group, excluded = [], [], []
    for case in suite.cases:
        rows = captures.get(case["id"]) or []
        if case["ambiguous"]:
            excluded.append(
                {"id": case["id"], "reason": "undecided: the case's key is marked ambiguous"}
            )
            continue
        if not rows:
            excluded.append({"id": case["id"], "reason": "unknown: no capture holds this case"})
            continue
        if {row["ref"] for row in rows} != set(case["decisive_refs"]):
            excluded.append(
                {
                    "id": case["id"],
                    "reason": "unknown: the capture's decisive references differ from the case's",
                }
            )
            continue
        served: dict[str, str] = {}
        for row in rows:
            if row["A"]:
                served[row["ref"]] = "recall"
            elif row["found"] and served.get(row["ref"]) != "recall":
                served[row["ref"]] = "search"
        # A reference the capture could not map to a page or row was never measured, so it proves nothing.
        unmapped = {row["ref"] for row in rows if row["unmapped"]} - set(served)
        if [ref for ref in case["decisive_refs"] if ref not in served and ref not in unmapped]:
            selected.append(case)
            continue
        if unmapped:
            excluded.append(
                {
                    "id": case["id"],
                    "reason": f"unknown: {len(unmapped)} decisive references were never mapped",
                }
            )
            continue
        by = defaultdict(int)
        for how in served.values():
            by[how] += 1
        served_group.append(
            {
                "id": case["id"],
                "reason": f"served: all {len(served)} decisive references reached the agent"
                f" ({by['recall']} by recall, {by['search']} by search only)",
            }
        )
    return selected, served_group, excluded
