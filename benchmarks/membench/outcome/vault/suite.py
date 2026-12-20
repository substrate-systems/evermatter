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

from recall_parity import reach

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
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Suite:
    path: Path
    inputs: dict[str, dict[str, str]]
    cases: list[dict]
    #: The SHA-256 of the configuration and of every file it names, other than the frozen inputs.
    digests: dict[str, str] = field(default_factory=dict)
    #: Verified per-reference rows from the configured impact captures.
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


def _config(path: Path | None = None) -> tuple[Path, dict, bytes]:
    path = path or config_path()
    if not path.is_file():
        raise SuiteError(
            f"no vault-suite configuration at {path}; set {CONFIG_ENV} to the private file"
        )
    raw = path.read_bytes()
    return path, json.loads(raw), raw


def _checked_inputs(config: dict) -> dict[str, dict[str, str]]:
    inputs = config.get("inputs") or {}
    for name, entry in inputs.items():
        missing = [key for key in INPUT_KEYS if not entry.get(key)]
        if missing:
            raise SuiteError(f"inputs {name!r} lacks {', '.join(missing)}")
    return inputs


def _refuse_case_inputs(entry: dict, case_paths: set[Path]) -> None:
    vault, seed = [Path(entry[key]).resolve() for key in ("vault", "embedding_seed")]
    records = Path(entry["records"]).resolve()
    if any(
        case == records or case.is_relative_to(vault) or case.is_relative_to(seed)
        for case in case_paths
    ):
        raise SuiteError("keep case files outside the frozen inputs")


def load_build_inputs(name: str, path: Path | None = None) -> dict[str, str]:
    """Read the input entry and check case paths without opening those files."""
    path, config, _raw = _config(path)
    inputs = _checked_inputs(config)
    if name not in inputs:
        raise SuiteError(f"the configuration has no inputs {name!r}")
    private_paths = {
        Path(file).resolve()
        for file in (
            path,
            *(config.get("case_files") or []),
            *(config.get("heldout") or []),
            *(row["file"] for row in config.get("impact") or []),
        )
    }
    _refuse_case_inputs(inputs[name], private_paths)
    return inputs[name]


def load(
    path: Path | None = None,
    *,
    decision_run: bool = False,
    verified_fixtures: dict[Path, str] | None = None,
    required_fixtures: frozenset[Path] = frozenset(),
) -> Suite:
    """Load configured cases and impact captures, verifying receipt-bound bytes before parsing."""
    if decision_run and verified_fixtures is None:
        raise SuiteError("verify the released fixture receipt before loading decision cases")
    path, config, raw = _config(path)
    inputs = _checked_inputs(config)
    digests = {"config": hashlib.sha256(raw).hexdigest()}
    # Resolve aliases before opening case data, including impact captures.
    heldout = {Path(name).resolve() for name in config.get("heldout") or []}
    for entry in inputs.values():
        _refuse_case_inputs(entry, heldout)
    impact = config.get("impact") or []
    if any(Path(entry["file"]).resolve() in heldout for entry in impact):
        raise SuiteError("a held-out case file cannot be used as an impact capture")
    configured = {Path(file).resolve() for file in config.get("case_files") or []}
    if decision_run and verified_fixtures is not None:
        fixtures = configured | {Path(entry["file"]).resolve() for entry in impact}
        if (
            not heldout
            or not heldout <= configured
            or not required_fixtures <= fixtures <= verified_fixtures.keys()
        ):
            raise SuiteError(
                "the configuration must serve every required fixture and the released receipt must cover the sealed set"
            )

    def read_fixture(file: Path, key: str) -> object:
        content = file.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if verified_fixtures is not None and digest != verified_fixtures.get(file.resolve()):
            raise SuiteError(f"{file.name} differs from the verified fixture receipt")
        digests[key] = digest
        return json.loads(content)

    cases: list[dict] = []
    seen: set[str] = set()
    for index, name in enumerate(config.get("case_files") or []):
        case_file = Path(name)
        if case_file.resolve() in heldout and not decision_run:
            raise SuiteError(
                f"{case_file.name} is a held-out case file; only a decision run (--decision-run) reads it"
            )
        digest_key = f"case:{index}:{case_file.name}"
        for case in read_fixture(case_file, digest_key):
            if problem := _case_problem(case):
                raise SuiteError(f"a case in {case_file.name} {problem}")
            if case["id"] in seen:
                raise SuiteError(f"case {case['id']} appears twice")
            seen.add(case["id"])
            cases.append(case)
    if not cases:
        raise SuiteError(f"{path} names no case file with cases")
    impact_rows = []
    for index, entry in enumerate(impact):
        file = Path(entry["file"])
        impact_rows.extend(
            read_fixture(file, f"impact:{index}:{file.name}:{entry['arm']}")[entry["arm"]]
        )
    builds = config.get("builds") or {}
    if not isinstance(builds, dict) or not all(
        isinstance(name, str) and isinstance(digest, str) for name, digest in builds.items()
    ):
        raise SuiteError("the configuration's builds object must map build names to digest strings")
    return Suite(path, inputs, cases, digests, impact_rows, builds)


def frozen_identity(entry: dict[str, str]) -> dict[str, str]:
    """Verify the frozen vault and name the exact Records and semantic seed bytes."""
    records = Path(entry["records"])
    if records.is_symlink() or not records.is_file():
        raise SuiteError("the frozen Records input must be a real file")
    if any(records.with_name(records.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise SuiteError("checkpoint the frozen Records input before using it")
    try:
        snapshot = reach.snapshot_digest(Path(entry["vault"]))
        seed = reach.snapshot_digest(Path(entry["embedding_seed"]))
    except reach.ReachError as error:
        raise SuiteError(str(error)) from error
    if snapshot != entry["snapshot_sha256"]:
        raise SuiteError("the vault snapshot's bytes differ from the configured digest")
    return {"snapshot_sha256": snapshot, "records": _digest(records), "embedding_seed": seed}


def input_digests(suite: Suite, names: set[str]) -> dict[str, dict[str, str]]:
    return {name: frozen_identity(suite.inputs[name]) for name in sorted(names)}


def primary_arm() -> dict:
    return next(row for row in json.loads(ARMS_FILE.read_text()) if row["code"] == "S")


def arms(codes: list[str] | None, suite: Suite) -> list[dict]:
    """The arms table rows to run, in the table's order; every row names inputs the configuration holds."""
    table = json.loads(ARMS_FILE.read_text(encoding="utf-8"))
    known = [row["code"] for row in table]
    unknown = sorted(set(codes or []) - set(known))
    if unknown:
        raise SuiteError(f"no arm {', '.join(unknown)}; the arms table holds {', '.join(known)}")
    # Frozen builds run in their own draws. Default to the original unbuilt arms.
    chosen = [row for row in table if (row["code"] in codes if codes else not row.get("build"))]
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
        for row in suite.impact:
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
