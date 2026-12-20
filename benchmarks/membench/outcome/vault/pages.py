"""Build arm W's subject pages once, as a frozen input every later run reuses.

The builder writes on a served copy of the frozen vault, blind to the cases. A finished build lives under
``RUN_ROOT/pages/<digest>``, where the digest binds the build record and its golden copy. A suite configuration
names that digest in its top-level ``builds`` object, and arm W verifies it before copying the pages.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from recall_parity.reach import ReachError, snapshot_digest

from evermatter import indexes, layout, relation_review, state_paths
from evermatter.collection_store import replica
from evermatter.find_results import wikilink_references
from evermatter.vault import kb_root, parse_frontmatter

from .. import billing, workspace
from .. import record as outcome_record
from ..clbench.run import QuestionLog
from ..isolation import OAUTH_TOKEN_VARIABLE
from . import run, state, suite, trace

BUILD_SUBJECT_PAGES = "subject-pages"
SERVER = run.SERVER
# The CLI needs its login home and executable path. The suite's billing code alone supplies the auth token.
BUILDER_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
    "CLAUDE_CONFIG_DIR",
    OAUTH_TOKEN_VARIABLE,
)


class BuildError(RuntimeError):
    """The subject-page build cannot become a frozen input."""


@dataclass(frozen=True)
class BuildSettings:
    subjects: int = 40
    subjects_per_pass: int = 8
    budget_usd_per_pass: float = 3.0


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A failed settlement must leave the pre-launch reservation readable.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def pages_root() -> Path:
    return workspace.RUN_ROOT / "pages"


def golden_digest(golden: Path) -> str:
    """Hash the exact vault and tracked state paths and bytes."""
    vault = snapshot_digest(golden / "vault")
    stored = snapshot_digest(golden / "exomem-state", skip=state.UNTRACKED)
    return hashlib.sha256(bytes.fromhex(vault) + bytes.fromhex(stored)).hexdigest()


def build_digest(record: dict) -> str:
    content = {key: value for key, value in record.items() if key != "digest"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def builder_session_env() -> dict[str, str]:
    """Keep the selected subscription and exclude all parent session handles and fixture paths."""
    floor, _ = run.claude_env()
    return {key: floor[key] for key in BUILDER_ENV if key in floor}


async def builder_tools(config: dict) -> dict[str, list[str]]:
    """Allow read-only tools and the one governed create operation."""
    tools = await run.server_tools(config)
    return {
        "read": tools["read"],
        "additive": [name for name in tools["write"] if name == "create_note"],
        "disallowed": [name for name in tools["write"] if name != "create_note"],
    }


TRASH_DIR = "_trash"


def _serving_files(vault: Path) -> dict[str, Path]:
    managed = kb_root(vault)
    database = replica.replica_path(vault, layout=layout.managed_of(vault).layout)
    # create_note and delete_file maintain these product pages as part of the governed write.
    housekeeping = {
        managed / "index.md",
        managed / "log.md",
        indexes.sources_index_path(vault),
        managed / "Entities" / "index.md",
        *(
            database.with_name(database.name + suffix)
            for suffix in ("", "-wal", "-shm", "-journal")
        ),
    }
    if layout.managed_of(vault).layout is layout.Layout.NESTED:
        housekeeping.add(managed / "Notes" / "index.md")
    log_archive = managed / "_archive" / "logs"
    files = {}
    for path in vault.rglob("*"):
        if path.is_symlink():
            raise BuildError("the prepared and built vaults must not contain symlinks")
        if path.is_file() and path not in housekeeping and not path.is_relative_to(log_archive):
            files[path.relative_to(vault).as_posix()] = path
    return files


def _active_notes(files: dict[str, Path]) -> dict[str, Path]:
    return {
        relative: path
        for relative, path in files.items()
        if path.suffix.lower() == ".md" and TRASH_DIR not in Path(relative).parts
    }


def _same_file(before: Path, after: Path) -> bool:
    return (
        after.is_file()
        and before.stat().st_size == after.stat().st_size
        and workspace.sha256_of(before) == workspace.sha256_of(after)
    )


def check_pages(
    existing_vault: Path,
    built_vault: Path,
    *,
    created: set[str] | None = None,
    page_type: str | None = None,
    allowed_trashed: bool = False,
) -> dict:
    """Measure every active page the build added against the bytes of the existing notes it links.

    ``existing_vault`` is the prepared copy as it was before the builder started, never the frozen input:
    preparation's notes are existing. Generated indexes and logs are bookkeeping, and remain in the byte
    digest. Link resolution is the product's resolver over the built vault. A target that resolves to an existing note counts toward the cap; one that resolves to another
    added page is not broken and adds nothing. Cap zero is over cap.
    """
    from evermatter.vault import WikilinkResolver, normalize_wikilink

    existing_inputs = _serving_files(existing_vault)
    built_inputs = _serving_files(built_vault)
    existing_files, built_files = _active_notes(existing_inputs), _active_notes(built_inputs)

    def keys(files: dict[str, Path]) -> dict[str, str]:
        return {relative[:-3]: relative for relative in files}

    added = set(built_files) - set(existing_files)
    if created is not None:
        if added != created:
            raise BuildError(
                f"created pages and the converged vault differ: {sorted(added ^ created)}"
            )
        managed = kb_root(built_vault)
        write_receipts = managed.joinpath(*relation_review.REVIEW_FOLDER)
        trash = managed / TRASH_DIR
        unexpected = sorted(
            name
            for name in set(built_inputs) - set(existing_inputs) - added
            if not built_inputs[name].is_relative_to(write_receipts)
            and not (allowed_trashed and built_inputs[name].is_relative_to(trash))
        )
        if unexpected:
            raise BuildError(f"unexpected serving files added by the build: {unexpected}")
    existing_keys, built_keys = keys(existing_files), keys(built_files)
    existing_fold = {key.casefold(): relative for key, relative in existing_keys.items()}
    built_fold = {key.casefold(): relative for key, relative in built_keys.items()}
    resolver = WikilinkResolver(built_vault)
    pages = []
    for relative, page in sorted(built_files.items()):
        if relative in existing_files:
            continue
        content = page.read_bytes()
        frontmatter, body, _raw = parse_frontmatter(content.decode("utf-8"))
        if page_type is not None and frontmatter.get("type") != page_type:
            raise BuildError(f"the builder wrote {relative} with a different note type")
        linked, broken = [], []
        for link in wikilink_references(body):
            target = link.target
            canonical, warning = normalize_wikilink(target, built_vault, resolver=resolver)
            key = canonical.split("#", 1)[0].removesuffix(".md")
            found = existing_keys.get(key) or existing_fold.get(key.casefold())
            exists_beyond_existing = key in built_keys or key.casefold() in built_fold
            if warning is not None or (found is None and not exists_beyond_existing):
                broken.append(target)
            elif found is not None:
                linked.append(found)
        linked = sorted(set(linked))
        cap = sum(existing_files[name].stat().st_size for name in linked)
        size = len(content)
        over_cap = cap == 0 or size > cap
        pages.append(
            {
                "path": relative,
                "bytes": size,
                "sha256": hashlib.sha256(content).hexdigest(),
                "cap": cap,
                "linked_notes": linked,
                "broken_links": sorted(set(broken)),
                "over_cap": over_cap,
            }
        )
    existing_changed = sorted(
        relative
        for relative, existing in existing_inputs.items()
        if relative not in built_inputs or not _same_file(existing, built_inputs[relative])
    )
    return {
        "pages": pages,
        "over_cap": [page for page in pages if page["over_cap"]],
        "broken_links": [page for page in pages if page["broken_links"]],
        "existing_changed": existing_changed,
    }


class Subject(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1)
    notes: list[str] = Field(min_length=1)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    page_type: str = Field(min_length=1)
    subjects: list[Subject] = Field(min_length=1)


def parse_choice(reply: object, limit: int, existing: dict[str, Path]) -> Choice:
    try:
        choice = Choice.model_validate(reply)
    except ValidationError as error:
        raise BuildError("the choose pass did not return a valid structured choice") from error
    titles = {subject.title.casefold() for subject in choice.subjects}
    if len(choice.subjects) > limit or len(titles) != len(choice.subjects):
        raise BuildError(f"choose at most {limit} distinct subject titles")
    if any(note not in existing for subject in choice.subjects for note in subject.notes):
        raise BuildError("choose subjects with exact paths to existing vault notes")
    return choice


def choose_prompt(signals: dict, limit: int) -> str:
    return (
        "You are building subject pages in one knowledge vault before it is used. "
        "List and search the vault through the server's tools, read the vault's note-type registry "
        "through those tools, and choose subjects that recur in the vault and would benefit from one "
        "compiled page each. Use only evidence in the vault.\n\n"
        f"Subject signals, bounded by the harness:\n{json.dumps(signals, indent=2, ensure_ascii=False)}\n\n"
        f"Return at most {limit} subjects using the response schema. "
        "Choose a registered note type whose role is compiled. Every note path must name a vault note "
        "the page will summarise."
    )


def build_prompt(page_type: str, subjects: list[dict]) -> str:
    return (
        "Write one subject page per subject below, through the server's governed write tools. "
        f"Use note type {page_type!r} for each page. Wikilink every note the page summarises. "
        "A page must be at most the total size of the notes its wikilinks resolve to. "
        "Use only create_note, with detail=full so the full save receipt records the path. "
        "Read the note type's authoring instructions and include a valid semantic unit. "
        "Leave the sources field empty to avoid updating source pages. "
        "Skip an unsupported subject. Write concise pages and keep existing notes intact.\n\n"
        f"Subjects:\n{json.dumps(subjects, indent=2, ensure_ascii=False)}"
    )


def saved_pages(steps: list[dict]) -> list[str]:
    """The actual committed destinations reported by create_note, excluding previews and refusals."""
    paths = []
    for step in steps:
        if step.get("tool") != f"mcp__{SERVER}__create_note" or step.get("is_error"):
            continue
        result_text = step.get("result")
        if not result_text:
            raise BuildError("a create_note call has no receipt")
        diagnostics = json.loads(result_text).get("diagnostics", {})
        operation = diagnostics.get("operational", {})
        if operation.get("state") == "committed" and operation.get("mutated") is True:
            path = operation.get("path") or diagnostics.get("leaf_result", {}).get("path")
            if not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts:
                raise BuildError("a create_note receipt needs its full vault-relative destination")
            paths.append(path)
    return paths


# Documented terminal result subtypes whose total_cost_usd the CLI keeps; any other result keeps the full reservation.
SETTLED_SUBTYPES = frozenset({"success", "error_max_turns", run.BUDGET_STOP})


def _pass_record(
    build_dir: Path,
    config: dict,
    tools: dict[str, list[str]],
    *,
    number: int,
    kind: str,
    subjects: list[dict],
    prompt: str,
    settings: BuildSettings,
    budget: run.Budget,
    sessions: list[dict],
    model: str,
    effort: str,
) -> dict:
    """One builder session through the same CLI construction as a measured case session."""
    choosing = kind == "choose"
    reserved = settings.budget_usd_per_pass
    if not budget.admits(reserved):
        raise BuildError(f"the build's total budget refuses subject pages pass {number}")
    session_dir = build_dir / "sessions" / f"pass-{number}"
    session_dir.mkdir(parents=True)
    cwd = build_dir / f"cwd-{number}"
    cwd.mkdir()
    mcp_config = build_dir / "mcp-builder.json"
    additive = tools["additive"]
    allowed = [f"mcp__{SERVER}__{name}" for name in tools["read"] + ([] if choosing else additive)]
    disallowed = tools["disallowed"] + (additive if choosing else [])
    argv = [
        *run.session_prefix(
            subscription=True,
            model=model,
            budget_usd=reserved,
            reason=f"subject pages pass {number}",
            cwd=cwd,
        ),
        *run.actor_surface_flags(
            mcp_config=mcp_config,
            allowed_tools=",".join(allowed),
            tools="",
            plugin_dir=None,
            append_system_prompt_file=None,
        ),
    ]
    if disallowed:
        argv += ["--disallowedTools", ",".join(f"mcp__{SERVER}__{name}" for name in disallowed)]
    argv += ["--effort", effort]
    if choosing:
        argv += ["--json-schema", json.dumps(Choice.model_json_schema())]
    transcript = session_dir / "transcript.jsonl"
    log = QuestionLog(question_id=f"subject-pages-pass-{number}", index=0)
    started = time.monotonic()
    before = budget.spent_usd
    receipt = session_dir / "session.json"
    pending = {
        "pass": number,
        "kind": kind,
        "subjects": subjects,
        "status": "reserved",
        "cost_usd": None,
        "spend_verified": False,
        "budget_debit_usd": reserved,
        "budget_usd": reserved,
        "transcript": str(transcript.relative_to(build_dir)),
    }
    _write(receipt, pending)
    sessions.append(pending)
    budget.spent_usd = before + reserved
    interrupted = None
    failure = None
    status = None
    reply = None
    try:
        mcp_config.unlink(missing_ok=True)
        mcp_config.touch(mode=0o600)
        mcp_config.write_text(json.dumps({"mcpServers": {SERVER: config}}), encoding="utf-8")
        session = run.ClaudeSession(
            argv,
            builder_session_env(),
            cwd,
            transcript,
            model=model,
            exomem=True,
        )
        try:
            reply = session.send(prompt, log, run.SESSION_TIMEOUT_SECONDS)
        finally:
            log.seconds = round(time.monotonic() - started, 1)
            status = session.close()
    except KeyboardInterrupt as error:
        interrupted = error
        failure = "session interrupted"
    except (Exception, SystemExit) as error:  # noqa: BLE001 - settle the pass before refusing publication
        failure = f"session failed ({type(error).__name__})"
    finally:
        mcp_config.unlink(missing_ok=True)
    log.turns = 1
    traced = {}
    try:
        traced = trace.extract(transcript, result_chars=None)
    except (OSError, ValueError, AttributeError, TypeError) as error:
        failure = failure or f"session trace could not be read ({type(error).__name__})"

    # A transport fault or nonzero exit can follow a verifiable terminal estimate.
    cost = None
    results = traced.get("results", [])
    if len(results) != 1:
        failure = failure or "session needs exactly one terminal result to verify spend"
    elif results[0]["subtype"] not in SETTLED_SUBTYPES:
        # A crash result (error_during_execution) can reset the CLI's counters to zero; an unknown one is not trusted.
        failure = failure or "execution failed with incomplete cost counters"
    elif (
        not log.init
        or billing.of_key_source(log.init.get("apiKeySource")) != "subscription"
        # A builder sends exactly one turn. The session log retains only the first init.
        or traced["init_sources"] != [log.init["apiKeySource"]]
    ):
        failure = failure or "session did not verify its launch and billing context"
    else:
        amount = results[0]["total_cost_usd"]
        if type(amount) not in (int, float) or not 0 <= amount <= sys.float_info.max:
            failure = failure or "terminal result did not report a finite nonnegative cost"
        else:
            cost = amount

    # The CLI checks its limit between turns, so even the final result can exceed the reservation.
    debit = reserved if cost is None else cost
    budget.spent_usd = before + debit
    paths = []
    possible = {*allowed, "StructuredOutput"} if choosing else set(allowed)
    if failure is None:
        if status != 0:
            failure = f"session exited with status {status}"
        elif log.results != 1 or log.harness_faults:
            failure = "session did not verify its launch and terminal result"
        elif debit > reserved or not budget.admits(0):
            failure = "reported cost exceeded the pass or build budget"
        elif log.faults:
            failure = "session reported a terminal error"
        elif log.permission_denials or any(name not in possible for name in log.tool_uses):
            failure = "session used a tool outside its surface"
        else:
            try:
                paths = saved_pages(traced["steps"])
            except (BuildError, ValueError, AttributeError, TypeError) as error:
                failure = f"session has an invalid create receipt ({type(error).__name__})"

    record = {
        **pending,
        "status": "failed" if failure else ("answered" if reply else "unanswered"),
        "choice": traced.get("structured_output") if choosing else None,
        "created": paths,
        "cost_usd": cost,
        "spend_verified": cost is not None,
        "budget_debit_usd": debit,
        "exit_status": status,
        "failure": failure,
        "tokens": log.usage,
        "seconds": log.seconds,
        "log": {**asdict(log), "notional_cost_usd": cost},
    }
    _write(receipt, record)
    sessions[-1] = record
    _write(session_dir / "trace.json", traced)
    if interrupted is not None:
        raise interrupted
    if failure:
        raise BuildError(f"subject pages pass {number}: {failure}; see {session_dir}")
    return record


def _finish_golden(build_dir: Path) -> Path:
    work, golden = build_dir / "work", build_dir / "golden"
    shutil.rmtree(golden)
    golden.mkdir()
    for name in state.UNTRACKED:
        shutil.rmtree(work / "exomem-state" / name, ignore_errors=True)
    for name in ("vault", "exomem-state"):
        (work / name).rename(golden / name)
    shutil.rmtree(work)
    return golden


def _remove_over_cap(work: Path, check: dict, arm_env: dict) -> list[dict]:
    removals = []
    for page in check["over_cap"]:
        removed = state.side(
            work,
            "remove-page",
            str(work / "vault"),
            page["path"],
            page["sha256"],
            arm_env=arm_env,
        )
        if removed["path"] != page["path"]:
            raise BuildError("the removal did not retire the requested subject page")
        removals.append(
            {
                "path": page["path"],
                "bytes": page["bytes"],
                "cap": page["cap"],
                "linked_notes": page["linked_notes"],
                "method": removed.get("method", "delete_file"),
                "trash_path": removed.get("trash_path"),
            }
        )
    return removals


def build_pages(
    inputs: dict[str, str],
    arm_env: dict[str, str],
    settings: BuildSettings,
    *,
    model: str,
    effort: str,
    total_budget_usd: float,
) -> Path:
    """Build pages once and keep the staging receipt if validation refuses publication."""
    run.check_usd("--total-budget-usd", total_budget_usd)
    run.check_usd("--budget-usd-per-pass", settings.budget_usd_per_pass)
    if not run.subscription_declared():
        raise BuildError(f"set {billing.ENV_VAR}=subscription to build subject pages")
    checkout = outcome_record.checkout_state(require_checkout=True)
    if checkout["product_dirty"]:
        raise BuildError("build subject pages from a clean product checkout")
    root = run.refuse_unsafe_out_dir(pages_root())
    source = suite.frozen_identity(inputs)
    peak_gib = state.preparation_disk_gib(inputs)
    workspace.admit_disk(root.parent, peak_gib)
    root.mkdir(parents=True, exist_ok=True)
    build_dir = Path(tempfile.mkdtemp(prefix=".working-", dir=root))
    budget = run.Budget(total_usd=total_budget_usd, spent_usd=0)
    sessions: list[dict] = []
    record: dict = {
        **checkout,
        "settings": asdict(settings),
        "snapshot_sha256": source["snapshot_sha256"],
        "source": source,
        "admitted_disk_gib": peak_gib,
        "work_slot": build_dir.name,
        "vault_state_key": state_paths.vault_state_key(build_dir / "work" / "vault"),
        "arm_env": arm_env,
        "total_budget_usd": total_budget_usd,
        "billing": billing.declared(),
        "model": model,
        "effort": effort,
    }
    try:
        prepare_record = state.prepare(build_dir, inputs, arm_env, settle=run.converge_served_copy)
        if prepare_record["source"] != source:
            raise BuildError("a frozen input changed while preparing the pages")
        work = build_dir / "work"
        vault = work / "vault"
        prepared_vault = build_dir / "golden" / "vault"
        existing = _active_notes(_serving_files(prepared_vault))
        server_config = Path(state.child_env(work)["EVERMATTER_CONFIG_PATH"])
        original_config = build_dir / "golden" / server_config.relative_to(work)
        prepared_turn = state.turn_rows(work)

        with state.store_unit(work, run.REPO_ROOT, arm_env) as unit:
            measured = run.measurement_env(unit, arm_env)
            with run.loopback_mcp(
                work, run.REPO_ROOT, run._mint(work, measured), remote_owner=True, arm_env=measured
            ) as config:
                tools = asyncio.run(builder_tools(config))
                if "create_note" not in tools["additive"]:
                    raise BuildError("the server offers no create_note tool")
                signals = state.side(work, "subject-signals", str(vault), arm_env=measured)

                def play_pass(kind: str, prompt: str, subjects: list[dict]) -> dict:
                    session = _pass_record(
                        build_dir,
                        config,
                        tools,
                        number=len(sessions) + 1,
                        kind=kind,
                        subjects=subjects,
                        prompt=prompt,
                        settings=settings,
                        budget=budget,
                        sessions=sessions,
                        model=model,
                        effort=effort,
                    )
                    return session

                choose = play_pass("choose", choose_prompt(signals, settings.subjects), [])
                choice = parse_choice(choose["choice"], settings.subjects, existing)
                type_row = state.side(
                    work, "page-type", str(vault), choice.page_type, arm_env=measured
                )
                if type_row.get("role") != "compiled":
                    raise BuildError(
                        f"choose a registered compiled note type, not {choice.page_type!r}"
                    )
                page_type = type_row["key"]
                subjects = [subject.model_dump() for subject in choice.subjects]
                for at in range(0, len(subjects), settings.subjects_per_pass):
                    chunk = subjects[at : at + settings.subjects_per_pass]
                    play_pass("write", build_prompt(page_type, chunk), chunk)
            created_paths = [path for session in sessions for path in session["created"]]
            created = set(created_paths)
            if len(created) != len(created_paths) or len(created) > len(subjects):
                raise BuildError("the builder must create at most one page per chosen subject")
            if not created:
                raise BuildError("the builder created no subject pages")
            final = run.converge_served_copy(vault, unit, arm_env, fresh_sweep=False)
            checked = check_pages(prepared_vault, vault, created=created, page_type=page_type)
            record.update(
                page_type=page_type,
                subjects=subjects,
                created=sorted(created),
                existing_changed=checked["existing_changed"],
                over_cap=checked["over_cap"],
                prepare=prepare_record,
                converges={"final": final},
            )
            if checked["existing_changed"]:
                raise BuildError(f"existing serving files changed: {checked['existing_changed']}")
            if len(checked["over_cap"]) * 4 > len(created):
                raise BuildError("more than a quarter of the subject pages are over cap")
            from ..incidents.store import OPERATOR_ENV

            owner_env = {**unit.environment(arm_env), OPERATOR_ENV: unit.operator}
            removals = _remove_over_cap(work, checked, owner_env)
            record["removals"] = removals
            if removals:
                record["converges"]["removal"] = run.converge_served_copy(
                    vault, unit, arm_env, fresh_sweep=False
                )
                retained = created - {page["path"] for page in removals}
                checked = check_pages(
                    prepared_vault,
                    vault,
                    created=retained,
                    page_type=page_type,
                    allowed_trashed=True,
                )
                if checked["existing_changed"] or checked["over_cap"]:
                    raise BuildError("the removal changed an existing note or left a page over cap")
        if (
            server_config.is_symlink()
            or server_config.exists() != original_config.exists()
            or (original_config.exists() and not _same_file(original_config, server_config))
        ):
            raise BuildError("the builder changed the prepared server configuration")
        # Builder reads can change later rankings even when the notes themselves never change.
        reset, differing = state.reset_turn_state(work, prepared_turn)
        if differing:
            raise BuildError(f"builder activity remains in the prepared state: {differing}")
        record["turn_state_reset"] = reset
        golden = _finish_golden(build_dir)
        record.update(
            sessions=sessions,
            pages=checked["pages"],
            broken_links=checked["broken_links"],
            total_cost_usd=budget.spent_usd,
            golden_sha256=golden_digest(golden),
        )
        digest = build_digest(record)
        record["digest"] = digest
        _write(build_dir / "build.json", record)
        target = root / digest
        build_dir.rename(target)
        return target
    except (Exception, SystemExit, KeyboardInterrupt) as error:
        record.update(sessions=sessions, budget_committed_usd=budget.spent_usd, refusal=str(error))
        _write(build_dir / "build-refused.json", record)
        if isinstance(error, (BuildError, KeyboardInterrupt)):
            raise
        raise BuildError(str(error)) from error


def checked_build(name: str, digest: str | None) -> tuple[Path, dict]:
    """The finished build ``digest`` names, proven byte for byte; preparing a built arm refuses otherwise."""
    if not digest:
        raise SystemExit(
            f"arm build {name!r} has no digest in the configuration; run `membench outcome vault build-pages`, "
            f'then set "builds": {{"{name}": "<digest>"}} in the configuration'
        )
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise SystemExit("configure the 64-character hexadecimal subject-pages digest")
    directory = pages_root() / digest
    record_file = directory / "build.json"
    golden = directory / "golden"
    if any(path.is_symlink() for path in (pages_root(), directory, record_file, golden)):
        raise SystemExit("the subject-pages build contains a symlink")
    if not record_file.is_file():
        raise SystemExit(f"no subject-pages build record at {record_file}; run build-pages first")
    record = _read(record_file)
    if record.get("digest") != digest or build_digest(record) != digest:
        raise SystemExit("the subject-pages build record does not match the configured digest")
    try:
        recomputed = golden_digest(golden)
    except ReachError as error:
        raise SystemExit(str(error)) from error
    if recomputed != record.get("golden_sha256"):
        raise SystemExit("the golden copy's vault or state bytes differ from the build record")
    return directory, record


def _work_path(directory: Path, record: dict) -> Path:
    name = record["work_slot"]
    if not name.startswith(".working-") or Path(name).name != name:
        raise BuildError("the subject-pages build names an invalid work location")
    slot = directory.parent / name
    work = slot / "work"
    if slot.is_symlink() or work.is_symlink() or (work / "vault").is_symlink():
        raise BuildError("the subject-pages work location must not contain a symlink")
    if state_paths.vault_state_key(work / "vault") != record["vault_state_key"]:
        raise BuildError(
            "use the build under its original run root so the copied store keeps its state identity"
        )
    return work


def require_compatible(
    directory: Path,
    record: dict,
    *,
    source: dict,
    arm_env: dict,
    revision: str,
    clean: bool = False,
) -> None:
    if record.get("source") != source or record.get("arm_env") != arm_env:
        raise BuildError("rebuild subject pages from this arm's frozen inputs and environment")
    if (
        not revision
        or record.get("product_revision") != revision
        or (clean and record.get("product_dirty") is not False)
    ):
        raise BuildError("rebuild subject pages on the matching product revision and checkout")
    _work_path(directory, record)


@contextmanager
def working_copy(directory: Path, record: dict, *, keep: bool = False):
    """Serve the copy at its original state identity, with one active draw per build."""
    work = _work_path(directory, record)
    slot = work.parent
    with run.exclusive(
        directory / "serve.lock", BuildError("another draw is serving this subject-pages build")
    ):
        if state.server_alive(work):
            raise BuildError("an earlier draw's server still holds this subject-pages build")
        # Product state includes the resolved vault path. Keep that identity and restore the same bytes
        # before each draw, while run evidence stays under the draw's own run id.
        shutil.rmtree(slot, ignore_errors=True)
        work.mkdir(parents=True, mode=0o700)
        golden = directory / "golden"
        try:
            for side in ("vault", "exomem-state"):
                shutil.copytree(
                    golden / side, work / side, copy_function=shutil.copy2, symlinks=True
                )
            if golden_digest(work) != record["golden_sha256"]:
                raise BuildError("the restored arm differs from the subject-pages build")
            yield work
        finally:
            if not keep and not state.server_alive(work):
                shutil.rmtree(slot)
