"""Build arm W's subject pages once, as a frozen input every later run reuses.

The builder writes on a served copy of the frozen vault, blind to the cases. A finished build lives under
``RUN_ROOT/pages/<digest>``, where the digest is of the built golden copy; a suite configuration names that
digest in its top-level ``builds`` object, and preparing arm W checks it before copying the pages.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .. import record as outcome_record
from .. import workspace
from ..clbench.run import QuestionLog
from . import run, state, trace

BUILD_SUBJECT_PAGES = "subject-pages"
SERVER = run.SERVER
OUTCOME_ENV_PREFIXES = ("EVERMATTER_OUTCOME_", "EXOMEM_OUTCOME_")


class BuildError(RuntimeError):
    """The subject-page build cannot become a frozen input."""


@dataclass(frozen=True)
class BuildSettings:
    subjects: int = 40
    subjects_per_pass: int = 8
    budget_usd_per_pass: float = 3.0


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def pages_root() -> Path:
    return workspace.RUN_ROOT / "pages"


def build_record_path(digest: str) -> Path:
    return pages_root() / digest / "build.json"


def golden_digest(golden: Path) -> str:
    """The frozen input's digest: the exact prepared vault and state signatures, in a stable JSON shape."""
    text = json.dumps(state.snapshot(golden), sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def builder_session_env() -> dict[str, str]:
    """The builder's actor environment with every outcome-suite variable removed."""
    env = run.claude_env()[0]
    return {key: value for key, value in env.items() if not key.startswith(OUTCOME_ENV_PREFIXES)}


async def builder_tools(config: dict) -> dict[str, object]:
    """The server's tools for the builder: read-only tools plus ``create_note``; every other tool is refused."""
    from fastmcp import Client

    async with Client({"mcpServers": {SERVER: config}}) as client:
        tools = await client.list_tools()
    out: dict[str, object] = {
        "read": [],
        "additive": [],
        "disallowed": [],
        "create_note_rewrites": False,
    }
    for tool in tools:
        annotations = tool.annotations
        read_only = bool(
            annotations
            and (
                getattr(annotations, "read_only_hint", None)
                if getattr(annotations, "read_only_hint", None) is not None
                else getattr(annotations, "readOnlyHint", False)
            )
        )
        if read_only:
            out["read"].append(tool.name)
        elif tool.name == "create_note":
            out["additive"].append(tool.name)
            schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}
            properties = schema.get("properties") if isinstance(schema, dict) else None
            out["create_note_rewrites"] = bool(
                {"path", "overwrite", "replace"} & set(properties or {})
            )
        else:
            out["disallowed"].append(tool.name)
    return {
        **{kind: sorted(names) for kind, names in out.items() if isinstance(names, list)},
        "create_note_rewrites": bool(out["create_note_rewrites"]),
    }


_LINK = re.compile(r"\[\[([^\[\]|]+)(?:\|[^\[\]]*)?\]\]")
TRASH_DIR = "_trash"


def wikilinks(text: str) -> list[str]:
    """The link targets of ``text``, without aliases or anchors."""
    return [match.group(1).split("#", 1)[0].strip() for match in _LINK.finditer(text)]


def _markdown_files(vault: Path, *, active_only: bool = True) -> dict[str, Path]:
    files = {}
    for path in vault.rglob("*.md"):
        if not path.is_file():
            continue
        relative = path.relative_to(vault).as_posix()
        if active_only and TRASH_DIR in Path(relative).parts:
            continue
        files[relative] = path
    return files


def check_pages(existing_vault: Path, built_vault: Path) -> dict:
    """Measure every active page the build added against the bytes of the existing notes it links.

    ``existing_vault`` is the prepared copy as it was before the builder started, never the frozen input:
    files the preparation itself added are existing notes. Link resolution is the product's resolver over the
    built vault. A target that resolves to an existing note counts toward the cap; one that resolves to another
    added page is not broken and adds nothing. Cap zero is over cap.
    """
    from evermatter.vault import WikilinkResolver, normalize_wikilink

    existing_files = _markdown_files(existing_vault)
    built_files = _markdown_files(built_vault)

    def keys(files: dict[str, Path]) -> dict[str, str]:
        return {relative[:-3]: relative for relative in files}

    existing_keys, built_keys = keys(existing_files), keys(built_files)
    existing_fold = {key.casefold(): relative for key, relative in existing_keys.items()}
    built_fold = {key.casefold(): relative for key, relative in built_keys.items()}
    resolver = WikilinkResolver(built_vault)
    pages = []
    for relative, page in sorted(built_files.items()):
        if relative in existing_files:
            continue
        text = page.read_text(encoding="utf-8")
        linked, broken = [], []
        for target in wikilinks(text):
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
        size = page.stat().st_size
        over_cap = cap == 0 or size > cap
        pages.append(
            {
                "path": relative,
                "bytes": size,
                "cap": cap,
                "linked_notes": linked,
                "broken_links": sorted(set(broken)),
                "over_cap": over_cap,
            }
        )
    existing_changed = sorted(
        relative
        for relative, existing in existing_files.items()
        if relative not in built_files
        or existing.read_bytes() != built_files[relative].read_bytes()
    )
    return {
        "pages": pages,
        "over_cap": [page for page in pages if page["over_cap"]],
        "broken_links": [page for page in pages if page["broken_links"]],
        "existing_changed": existing_changed,
    }


def parse_choice(reply: str) -> dict:
    """The last fenced JSON object of the choose pass's reply; anything else refuses the build."""
    blocks = re.findall(r"```(?:json)?\s*(.*?)\s*```", reply, flags=re.DOTALL | re.IGNORECASE)
    chosen = None
    for block in reversed(blocks):
        try:
            value = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            chosen = value
            break
    if chosen is None:
        raise BuildError("the choose pass ended without a parseable fenced JSON object")
    subjects = chosen.get("subjects")
    if (
        not isinstance(chosen.get("page_type"), str)
        or not chosen["page_type"].strip()
        or not isinstance(subjects, list)
        or not subjects
        or not all(
            isinstance(row, dict)
            and isinstance(row.get("title"), str)
            and row["title"].strip()
            and isinstance(row.get("notes"), list)
            and row["notes"]
            and all(isinstance(note, str) and note for note in row["notes"])
            for row in subjects
        )
    ):
        raise BuildError(
            "the choose pass's JSON object is not a page type with titled subjects and notes"
        )
    chosen["page_type"] = chosen["page_type"].strip()
    return chosen


def choose_prompt(signals: dict, limit: int) -> str:
    return (
        "You are building subject pages in one knowledge vault before it is used. "
        "List and search the vault through the server's tools, read the vault's note-type registry "
        "through those tools, and choose subjects that recur in the vault and would benefit from one "
        "compiled page each. Use only evidence in the vault.\n\n"
        f"Subject signals, bounded by the harness:\n{json.dumps(signals, indent=2, ensure_ascii=False)}\n\n"
        "End your reply with exactly one fenced JSON block of this shape, with at most "
        f"{limit} subjects:\n"
        '{"page_type": "<note-type key>", "subjects": [{"title": "...", "notes": '
        '["<vault-relative path>", ...]}]}\n'
        "Choose a registered note type whose role is compiled. Every note path must name a vault note "
        "the page will summarise."
    )


def build_prompt(page_type: str, subjects: list[dict]) -> str:
    return (
        "Write one subject page per subject below, through the server's governed write tools. "
        f"Use note type {page_type!r} for each page. Wikilink every note the page summarises. "
        "A page must be at most the total size of the notes its wikilinks resolve to. "
        "Never edit or delete an existing note. Write concise pages; omit rather than expand.\n\n"
        f"Subjects:\n{json.dumps(subjects, indent=2, ensure_ascii=False)}"
    )


def final_prompt(check: dict, *, can_rewrite: bool) -> str:
    broken = [
        {"path": page["path"], "broken_links": page["broken_links"]}
        for page in check["broken_links"]
    ]
    over_cap = [
        {"path": page["path"], "bytes": page["bytes"], "cap": page["cap"]}
        for page in check["over_cap"]
    ]
    if can_rewrite:
        repair = "fix every broken wikilink and trim every over-cap page by writing a new version of that page"
    else:
        repair = (
            "fix broken wikilinks only, by writing any missing target as a new page; create_note cannot "
            "write a new version of an existing page, so do not try to trim a page. The harness enforces size"
        )
    return (
        "The subject pages failed the build check. Through the server's governed write tools, "
        f"{repair}. Never edit or delete an existing note.\n\n"
        f"Over-cap pages:\n{json.dumps(over_cap, indent=2, ensure_ascii=False)}\n\n"
        f"Broken links:\n{json.dumps(broken, indent=2, ensure_ascii=False)}"
    )


def needs_final_pass(check: dict, *, can_rewrite: bool) -> bool:
    return bool(check["broken_links"] or (can_rewrite and check["over_cap"]))


def _pass_record(
    build_dir: Path,
    work: Path,
    config: dict,
    tools: dict[str, list[str]],
    *,
    number: int,
    kind: str,
    subjects: list[dict],
    prompt: str,
    settings: BuildSettings,
    budget: run.Budget,
    model: str,
    effort: str,
) -> dict:
    """One builder session through the same CLI construction as a measured case session."""
    if not budget.admits(settings.budget_usd_per_pass):
        raise BuildError(f"the build's total budget refuses subject pages pass {number}")
    session_dir = build_dir / "sessions" / f"pass-{number}"
    if session_dir.exists():
        earlier = sum(1 for _ in session_dir.parent.glob(f"pass-{number}-attempt-*")) + 1
        session_dir.rename(session_dir.parent / f"pass-{number}-attempt-{earlier}")
    session_dir.mkdir(parents=True)
    cwd = build_dir / f"cwd-{number}"
    shutil.rmtree(cwd, ignore_errors=True)
    cwd.mkdir()
    mcp_config = build_dir / "mcp-builder.json"
    mcp_config.unlink(missing_ok=True)
    mcp_config.touch(mode=0o600)
    mcp_config.write_text(json.dumps({"mcpServers": {SERVER: config}}), encoding="utf-8")
    allowed = [f"mcp__{SERVER}__{name}" for name in tools["read"] + tools["additive"]]
    argv = [
        *run.session_prefix(
            subscription=run.subscription_declared(),
            model=model,
            budget_usd=settings.budget_usd_per_pass,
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
    if tools["disallowed"]:
        argv += [
            "--disallowedTools",
            ",".join(f"mcp__{SERVER}__{name}" for name in tools["disallowed"]),
        ]
    argv += ["--effort", effort]
    transcript = session_dir / "transcript.jsonl"
    log = QuestionLog(question_id=f"subject-pages-pass-{number}", index=0)
    session = run.ClaudeSession(
        argv,
        builder_session_env(),
        cwd,
        transcript,
        model=model,
        exomem=True,
    )
    started = time.monotonic()
    reply = None
    try:
        try:
            reply = session.send(prompt, log, run.SESSION_TIMEOUT_SECONDS)
        finally:
            log.seconds = round(time.monotonic() - started, 1)
            session.close()
    except Exception as error:  # noqa: BLE001 - a builder session failure refuses the build
        raise BuildError(
            f"subject pages pass {number} failed: {type(error).__name__}: {error}"
        ) from error
    finally:
        mcp_config.unlink(missing_ok=True)
    log.turns = 1
    traced = trace.extract(transcript)
    (session_dir / "trace.json").write_text(json.dumps(traced, indent=2, ensure_ascii=False))
    record = {
        "pass": number,
        "kind": kind,
        "subjects": subjects,
        "status": "answered" if reply else "unanswered",
        "reply": reply or "",
        "cost_usd": round(log.notional_cost_usd, 4),
        "budget_usd": settings.budget_usd_per_pass,
        "tokens": log.usage,
        "seconds": log.seconds,
        "transcript": str(transcript),
        "log": asdict(log),
    }
    _write(session_dir / "session.json", record)
    budget.add(record)
    return record


def _copy_golden(build_dir: Path) -> None:
    work, golden = build_dir / "work", build_dir / "golden"
    shutil.rmtree(golden, ignore_errors=True)
    golden.mkdir()
    shutil.copytree(work / "vault", golden / "vault", copy_function=shutil.copy2)
    source_state = work / "exomem-state"
    shutil.copytree(
        source_state,
        golden / "exomem-state",
        copy_function=shutil.copy2,
        ignore=lambda directory, names: [
            name
            for name in names
            if (Path(directory) / name).relative_to(source_state).parts[0] in state.UNTRACKED
        ],
    )


def _total_budget(settings: BuildSettings) -> float:
    passes = math.ceil(settings.subjects / settings.subjects_per_pass) + 2
    return settings.budget_usd_per_pass * passes


def _remove_over_cap(work: Path, check: dict, arm_env: dict) -> list[dict]:
    removals = []
    for page in check["over_cap"]:
        removed = state.side(
            work,
            "remove-page",
            str(work / "vault"),
            page["path"],
            arm_env=arm_env,
        )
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
) -> Path:
    """Build subject pages once and publish them as ``pages/<digest>``; refuses by leaving the staging directory."""
    if not run.subscription_declared():
        from .. import billing

        billing.declare_credit_launcher()
    root = pages_root()
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    build_dir = root / f".building-{stamp}-{os.getpid()}"
    suffix = 1
    while build_dir.exists():
        suffix += 1
        build_dir = root / f".building-{stamp}-{os.getpid()}-{suffix}"
    build_dir.mkdir(parents=True)
    budget = run.Budget(total_usd=_total_budget(settings), spent_usd=0)
    sessions: list[dict] = []
    record: dict = {"settings": asdict(settings), "snapshot_sha256": inputs["snapshot_sha256"]}
    try:
        prepare_record = state.prepare(build_dir, inputs, arm_env, settle=run.converge_served_copy)
        work = build_dir / "work"
        vault = work / "vault"
        # The existing-notes baseline is the prepared copy, after preparation's own files and store-mode views.
        shutil.copytree(vault, build_dir / "prepared-vault", copy_function=shutil.copy2)
        with state.store_unit(work, run.REPO_ROOT, arm_env) as unit:
            measured = run.measurement_env(unit, arm_env)
            with run.loopback_mcp(
                work,
                run.REPO_ROOT,
                run._mint(work, measured),
                remote_owner=True,
                arm_env=measured,
            ) as config:
                tools = asyncio.run(builder_tools(config))
                if "create_note" not in tools["additive"]:
                    raise BuildError(
                        "the server offers no create_note tool; the build cannot write pages"
                    )
                can_rewrite = bool(tools.get("create_note_rewrites"))
                signals = state.side(work, "subject-signals", str(vault), arm_env=measured)
                number = 1
                choose = _pass_record(
                    build_dir,
                    work,
                    config,
                    tools,
                    number=number,
                    kind="choose",
                    subjects=[],
                    prompt=choose_prompt(signals, settings.subjects),
                    settings=settings,
                    budget=budget,
                    model=model,
                    effort=effort,
                )
                sessions.append(choose)
                choice = parse_choice(choose["reply"])
                if len(choice["subjects"]) > settings.subjects:
                    raise BuildError(
                        f"the choose pass named {len(choice['subjects'])} subjects, over the cap {settings.subjects}"
                    )
                type_row = state.side(
                    work, "page-type", str(vault), choice["page_type"], arm_env=measured
                )
                if not type_row.get("registered") or type_row.get("role") != "compiled":
                    raise BuildError(
                        f"page type {choice['page_type']!r} is not a registered note type whose role is compiled"
                    )
                chunks = [
                    choice["subjects"][at : at + settings.subjects_per_pass]
                    for at in range(0, len(choice["subjects"]), settings.subjects_per_pass)
                ]
                for chunk in chunks:
                    number += 1
                    sessions.append(
                        _pass_record(
                            build_dir,
                            work,
                            config,
                            tools,
                            number=number,
                            kind="write",
                            subjects=chunk,
                            prompt=build_prompt(choice["page_type"], chunk),
                            settings=settings,
                            budget=budget,
                            model=model,
                            effort=effort,
                        )
                    )
                before = check_pages(build_dir / "prepared-vault", vault)
                if needs_final_pass(before, can_rewrite=can_rewrite):
                    number += 1
                    sessions.append(
                        _pass_record(
                            build_dir,
                            work,
                            config,
                            tools,
                            number=number,
                            kind="repair",
                            subjects=[],
                            prompt=final_prompt(before, can_rewrite=can_rewrite),
                            settings=settings,
                            budget=budget,
                            model=model,
                            effort=effort,
                        )
                    )
                    final_status = "ran"
                else:
                    final_status = "skipped"
            final_converge = run.converge_served_copy(vault, unit, arm_env)
            after = check_pages(build_dir / "prepared-vault", vault)
            owner_env = unit.environment(arm_env)
            if getattr(unit, "operator", None):
                from ..incidents.store import OPERATOR_ENV

                owner_env[OPERATOR_ENV] = unit.operator
            removals = _remove_over_cap(work, after, owner_env)
            if removals:
                removal_converge = run.converge_served_copy(vault, unit, arm_env)
                after = check_pages(build_dir / "prepared-vault", vault)
            else:
                removal_converge = None
        removed_share = (
            len(removals) / len(after["pages"] + removals) if after["pages"] or removals else 0
        )
        refusal_reasons = []
        if after["existing_changed"]:
            refusal_reasons.append("existing notes changed")
        if removed_share > 0.25:
            refusal_reasons.append("more than a quarter of the pages were over cap")
        record.update(
            {
                "model": model,
                "effort": effort,
                "page_type": choice["page_type"],
                "subjects": choice["subjects"],
                "sessions": sessions,
                "pages": after["pages"],
                "over_cap_before_final": before["over_cap"],
                "broken_links_before_final": before["broken_links"],
                "broken_links": after["broken_links"],
                "final_pass": final_status,
                "create_note_rewrites": can_rewrite,
                "removals": removals,
                "existing_changed": after["existing_changed"],
                "total_cost_usd": round(sum(run.committed_usd(session) for session in sessions), 4),
                "prepare": prepare_record,
                "converges": {
                    "prepare": prepare_record.get("served_settle"),
                    "final": final_converge,
                    "removal": removal_converge,
                },
                "product_revision": outcome_record.checkout_state()["product_revision"],
            }
        )
        if refusal_reasons:
            record["refusal"] = "; ".join(refusal_reasons)
            _write(build_dir / "build-refused.json", record)
            raise BuildError(f"the subject-pages build is refused: {record['refusal']}")
        _copy_golden(build_dir)
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(build_dir / "prepared-vault", ignore_errors=True)
        digest = golden_digest(build_dir / "golden")
        record["digest"] = digest
        record["golden_sha256"] = digest
        _write(build_dir / "build.json", record)
        target = root / digest
        if target.exists():
            raise BuildError(f"the build's digest directory already exists at {target}")
        build_dir.rename(target)
        return target
    except Exception as error:
        if isinstance(error, BuildError):
            reason = str(error)
        else:
            reason = f"{type(error).__name__}: {error}"
        refused = build_dir / "build-refused.json"
        if build_dir.exists() and not refused.exists():
            record["sessions"] = sessions
            record["refusal"] = reason
            _write(refused, record)
        if isinstance(error, BuildError):
            raise
        raise BuildError(reason) from error


def checked_build(name: str, digest: str | None) -> tuple[Path, dict]:
    """The finished build ``digest`` names, proven byte for byte; preparing a built arm refuses otherwise."""
    if not digest:
        raise SystemExit(
            f"arm build {name!r} has no digest in the configuration; run `membench outcome vault build-pages`, "
            f'then set "builds": {{"{name}": "<digest>"}} in the configuration'
        )
    directory = pages_root() / digest
    record_file = directory / "build.json"
    if not record_file.is_file():
        raise SystemExit(
            f"no subject-pages build record at {record_file}; run `membench outcome vault build-pages` "
            "and set the digest it prints in the configuration"
        )
    record = _read(record_file)
    if record.get("digest") != digest:
        raise SystemExit(
            f"the build record at {record_file} carries digest {record.get('digest')}, not the configured {digest}"
        )
    golden = directory / "golden"
    recomputed = golden_digest(golden)
    if recomputed != digest:
        raise SystemExit(
            f"the golden copy under {directory} recomputes to {recomputed}, not the configured digest {digest}"
        )
    return directory, record
