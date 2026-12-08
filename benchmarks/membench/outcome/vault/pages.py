"""Build arm W's subject pages on a served copy of the frozen vault, blind to the cases."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from ..clbench.run import QuestionLog
from . import run, state, trace

BUILD_SUBJECT_PAGES = "subject-pages"
SERVER = run.SERVER


class BuildError(RuntimeError):
    """The subject-page build cannot become the arm's baseline."""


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


async def builder_tools(config: dict) -> dict[str, list[str]]:
    """The server's tools for the builder: read-only tools, explicitly additive writes, and the rest refused."""
    from fastmcp import Client

    async with Client({"mcpServers": {SERVER: config}}) as client:
        tools = await client.list_tools()
    out: dict[str, list[str]] = {"read": [], "additive": [], "disallowed": []}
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
        destructive = None
        if annotations:
            destructive = getattr(annotations, "destructive_hint", None)
            if destructive is None:
                destructive = getattr(annotations, "destructiveHint", None)
        if read_only:
            out["read"].append(tool.name)
        elif destructive is False:
            out["additive"].append(tool.name)
        else:
            out["disallowed"].append(tool.name)
    return {kind: sorted(names) for kind, names in out.items()}


_LINK = re.compile(r"\[\[([^\[\]|]+)(?:\|[^\[\]]*)?\]\]")


def wikilinks(text: str) -> list[str]:
    """The link targets of ``text``, without aliases or anchors."""
    return [match.group(1).split("#", 1)[0].strip() for match in _LINK.finditer(text)]


def check_pages(frozen_vault: Path, built_vault: Path) -> dict:
    """Measure every page the build added against the bytes of the frozen notes it links.

    Link resolution is the product's ``WikilinkResolver`` over the built vault, so paths, file stems
    and frontmatter titles mean what a writer's links mean there. A target that resolves to a frozen
    note counts toward the cap; one that resolves to another page the build added is not broken and
    adds nothing. A page that resolves no frozen note has cap zero and is over its cap, whatever its
    own size.
    """
    from evermatter.vault import WikilinkResolver, normalize_wikilink

    frozen_files = {
        path.relative_to(frozen_vault).as_posix(): path
        for path in frozen_vault.rglob("*.md")
        if path.is_file()
    }
    built_files = {
        path.relative_to(built_vault).as_posix(): path
        for path in built_vault.rglob("*.md")
        if path.is_file()
    }

    def keys(files: dict[str, Path]) -> dict[str, str]:
        return {relative[:-3]: relative for relative in files}

    frozen_keys, built_keys = keys(frozen_files), keys(built_files)
    frozen_fold = {key.casefold(): relative for key, relative in frozen_keys.items()}
    built_fold = {key.casefold(): relative for key, relative in built_keys.items()}
    resolver = WikilinkResolver(built_vault)
    pages = []
    for relative, page in sorted(built_files.items()):
        if relative in frozen_files:
            continue
        text = page.read_text(encoding="utf-8")
        linked, broken = [], []
        for target in wikilinks(text):
            canonical, warning = normalize_wikilink(target, built_vault, resolver=resolver)
            key = canonical.split("#", 1)[0].removesuffix(".md")
            found = frozen_keys.get(key) or frozen_fold.get(key.casefold())
            exists_beyond_frozen = key in built_keys or key.casefold() in built_fold
            if warning is not None or (found is None and not exists_beyond_frozen):
                broken.append(target)
            elif found is not None:
                linked.append(found)
        linked = sorted(set(linked))
        cap = sum(frozen_files[name].stat().st_size for name in linked)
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
        for relative, frozen in frozen_files.items()
        if relative in built_files and frozen.read_bytes() != built_files[relative].read_bytes()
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


def final_prompt(check: dict) -> str:
    over_cap = [
        {"path": page["path"], "bytes": page["bytes"], "cap": page["cap"]}
        for page in check["over_cap"]
    ]
    broken = [
        {"path": page["path"], "broken_links": page["broken_links"]}
        for page in check["broken_links"]
    ]
    return (
        "The subject pages failed the build check. Through the server's governed write tools, "
        "trim or delete every over-cap page so each page is at most the total size of the notes "
        "its wikilinks resolve to, and fix every broken wikilink. Never edit or delete an existing note.\n\n"
        f"Over-cap pages:\n{json.dumps(over_cap, indent=2, ensure_ascii=False)}\n\n"
        f"Broken links:\n{json.dumps(broken, indent=2, ensure_ascii=False)}"
    )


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
        raise BuildError(f"the run's total budget refuses subject pages pass {number}")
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
        run.claude_env()[0],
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


def _settings_mismatch(stored: dict, settings: BuildSettings, snapshot_sha256: str) -> list[str]:
    mismatched = []
    if stored.get("settings") != asdict(settings):
        mismatched.append("settings")
    if stored.get("snapshot_sha256") != snapshot_sha256:
        mismatched.append("snapshot_sha256")
    return mismatched


def ensure(
    run_dir: Path,
    inputs: dict[str, str],
    arm_env: dict[str, str],
    settings: BuildSettings,
    budget: run.Budget,
    *,
    model: str,
    effort: str,
) -> Path:
    """Reuse or make the subject-pages build under ``run_dir/builds/subject-pages``.

    The builder receives only the frozen inputs, the arm environment and these build settings; it never
    receives the suite, its cases or the suite configuration path.
    """
    build_dir = run_dir / "builds" / BUILD_SUBJECT_PAGES
    record_path = build_dir / "build.json"
    refusal_path = build_dir / "build-refused.json"
    if record_path.exists():
        stored = _read(record_path)
        if mismatched := _settings_mismatch(stored, settings, inputs["snapshot_sha256"]):
            raise SystemExit(
                f"the subject-pages build at {build_dir} differs in {', '.join(mismatched)}"
            )
        return build_dir
    if refusal_path.exists():
        raise BuildError(
            f"the subject-pages build at {build_dir} was refused; see build-refused.json"
        )
    if build_dir.exists():
        for name in ("work", "golden"):
            shutil.rmtree(build_dir / name, ignore_errors=True)
    build_dir.mkdir(parents=True, exist_ok=True)

    def settle(vault: Path, unit, env):
        return run.converge_served_copy(vault, unit, env)

    prepare_record = state.prepare(build_dir, inputs, arm_env, settle=settle)
    work = build_dir / "work"
    vault = work / "vault"
    sessions: list[dict] = []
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
            before = state.side(
                work, "check-pages", str(Path(inputs["vault"])), str(vault), arm_env=measured
            )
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
                    prompt=final_prompt(before),
                    settings=settings,
                    budget=budget,
                    model=model,
                    effort=effort,
                )
            )
        after = state.side(
            work, "check-pages", str(Path(inputs["vault"])), str(vault), arm_env=measured
        )
        trimmed = []
        before_over = {page["path"]: page for page in before["over_cap"]}
        after_pages = {page["path"]: page for page in after["pages"]}
        for path, page in before_over.items():
            later = after_pages.get(path)
            if later is None or not later["over_cap"]:
                trimmed.append(
                    {
                        "path": path,
                        "before_bytes": page["bytes"],
                        "cap": page["cap"],
                        "after_bytes": later["bytes"] if later else 0,
                        "deleted": later is None,
                    }
                )
        refusals = [
            {
                "path": page["path"],
                "bytes": page["bytes"],
                "cap": page["cap"],
                "broken_links": page["broken_links"],
                "reasons": ["over_cap"],
            }
            for page in after["pages"]
            if page["over_cap"]
        ]
        if refusals:
            refusal = {
                "settings": asdict(settings),
                "snapshot_sha256": inputs["snapshot_sha256"],
                "page_type": choice["page_type"],
                "subjects": choice["subjects"],
                "sessions": sessions,
                "pages": after["pages"],
                "over_cap_before_final": before["over_cap"],
                "broken_links_before_final": before["broken_links"],
                "broken_links": after["broken_links"],
                "trimmed": trimmed,
                "refusals": refusals,
                "existing_changed": after["existing_changed"],
            }
            _write(refusal_path, refusal)
            raise BuildError(
                f"the subject-pages build is refused: {len(refusals)} pages remain over cap"
            )
        final_converge = run.converge_served_copy(vault, unit, arm_env)
    _copy_golden(build_dir)
    record = {
        "settings": asdict(settings),
        "snapshot_sha256": inputs["snapshot_sha256"],
        "model": model,
        "effort": effort,
        "page_type": choice["page_type"],
        "subjects": choice["subjects"],
        "sessions": sessions,
        "pages": after["pages"],
        "over_cap_before_final": before["over_cap"],
        "broken_links_before_final": before["broken_links"],
        "broken_links": after["broken_links"],
        "trimmed": trimmed,
        "refusals": [],
        "existing_changed": after["existing_changed"],
        "total_cost_usd": round(sum(run.committed_usd(session) for session in sessions), 4),
        "prepare": prepare_record,
        "converges": {"prepare": prepare_record.get("served_settle"), "final": final_converge},
        "baseline": state.snapshot(build_dir / "golden"),
    }
    _write(record_path, record)
    return build_dir
