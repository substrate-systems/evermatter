"""A session's trace: every tool call with its arguments, each result's text and length, the hooks that ran,
and the answer.

``extract`` reads a session's stream-json transcript into ``trace.json``, which keeps an excerpt of each
result for display. ``show`` prints one case's trace compactly next to its decisive references and key facts,
so a person can mark the first step that went wrong: (a) the agent never searched for or found a decisive
note, (b) it found one but did not open or follow it, (c) it opened it but answered wrong or incompletely.
The marks that suggest the step read each result's full text from the transcript, not the excerpt.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..clbench.run import injected_chars

#: ``trace.json`` keeps a result's text up to this length, for display; its full length is kept beside it.
RESULT_CHARS = 4000
#: The prefix of the line the credits launcher prints when its session ends (its documented summary).
LAUNCHER_PREFIX = "harness claude-credits:"
CLASSES = {
    "a": "never searched for or found a decisive note",
    "b": "found a decisive note but did not open or follow it",
    "c": "opened the decisive notes but answered wrong or incompletely",
}


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
    return ""


def extract(transcript: Path, result_chars: int | None = RESULT_CHARS) -> dict:
    """The ordered steps of one session's transcript, its answer, its result fields, its hooks and the launcher's lines.

    Each result's text is cut to ``result_chars``; ``None`` keeps it whole.
    """
    steps: list[dict] = []
    by_id: dict[str, dict] = {}
    out: dict = {
        "steps": steps,
        "answer": None,
        "result_subtypes": [],
        "init_sources": [],
        "results": [],
        "hooks": [],
        "launcher": [],
    }
    if not transcript.exists():
        return out
    for line in transcript.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if line.startswith(LAUNCHER_PREFIX):
                out["launcher"].append(line)
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            out["init_sources"].append(event.get("apiKeySource"))
        elif kind == "assistant":
            for block in (event.get("message") or {}).get("content") or []:
                if block.get("type") == "text" and block.get("text", "").strip():
                    steps.append({"kind": "text", "text": block["text"]})
                elif block.get("type") == "tool_use":
                    step = {
                        "kind": "tool",
                        "tool": block.get("name"),
                        "input": block.get("input"),
                        "result": None,
                    }
                    steps.append(step)
                    by_id[block.get("id")] = step
        elif kind == "user":
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    text = _text(block.get("content"))
                    step = by_id.get(block.get("tool_use_id"))
                    if step is not None:
                        step["result"] = text[:result_chars] if result_chars else text
                        step["result_chars"] = len(text)
                        step["is_error"] = bool(block.get("is_error"))
        elif kind == "system" and event.get("subtype") == "hook_response":
            out["hooks"].append(
                {
                    "event": event.get("hook_event"),
                    "exit_code": event.get("exit_code"),
                    "chars": injected_chars(event),
                }
            )
        elif kind == "result":
            out["answer"] = event.get("result")
            if "structured_output" in event:
                out["structured_output"] = event["structured_output"]
            out["result_subtypes"].append(event.get("subtype"))
            out["results"].append(
                {
                    key: event.get(key)
                    for key in (
                        "subtype",
                        "is_error",
                        "num_turns",
                        "duration_ms",
                        "total_cost_usd",
                        "usage",
                    )
                }
            )
    return out


def identifiers(case: dict, vault: Path | None = None) -> dict[str, list[str]]:
    """The exact strings that name each decisive reference in a tool's arguments or results.

    A page reference is its vault path and, when ``vault`` holds the page, the memory id in its front
    matter, which search results and ``read_page`` calls carry. A row reference may appear as its item key.
    A wikilink to a page is matched by ``linked_pages``, not here.
    """
    from evermatter import memory_refs

    keys = {row.get("ref"): row.get("item_key") for row in case.get("decisive_rows") or []}
    out = {}
    for ref in case["decisive_refs"]:
        names = [ref]
        page = vault / ref if vault is not None else None
        if page is not None and page.is_file():
            identity = memory_refs.identity_from_markdown(
                page.read_text(encoding="utf-8", errors="replace")
            )
            if identity:
                names.append(identity)
        if keys.get(ref):
            names.append(keys[ref])
        out[ref] = names
    return out


def _texts(value) -> list[str]:
    """Every string in a decoded tool result, so a page body that a JSON result embeds is read unescaped."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _texts(item)]
    if isinstance(value, list):
        return [text for item in value for text in _texts(item)]
    return []


def linked_pages(result: str, vault: Path, resolver) -> set[str]:
    """The vault paths, without ``.md``, of the pages a tool result links to.

    The product's own parser reads the wikilinks and its resolver resolves them, so a link counts exactly when
    the product would follow it: by title in any case, by file name, or by path.
    """
    from evermatter.find_results import wikilink_references
    from evermatter.vault import normalize_wikilink

    try:
        texts = _texts(json.loads(result))
    except ValueError:
        texts = [result]
    pages = set()
    for text in texts:
        for link in wikilink_references(text):
            if not link.target:
                continue
            canonical, warning = normalize_wikilink(link.target, vault, resolver=resolver)
            if warning is None:
                pages.add(canonical.partition("#")[0])
    return pages


def marks(steps: list[dict], case: dict, vault: Path | None = None) -> dict[str, dict]:
    """For each decisive reference: the first tool step whose result names it or links to it, and the first
    whose arguments name it."""
    found: dict[str, dict] = {ref: {"seen": None, "opened": None} for ref in case["decisive_refs"]}
    names_of = identifiers(case, vault)
    pages = {ref.removesuffix(".md"): ref for ref in case["decisive_refs"] if ref.endswith(".md")}
    resolver = None
    if vault is not None and pages:
        from evermatter.vault import WikilinkResolver

        resolver = WikilinkResolver(vault)  # built once per trace: it walks the frozen vault
    number = 0
    for step in steps:
        if step["kind"] != "tool":
            continue
        number += 1
        result = step.get("result") or ""
        arguments = json.dumps(step.get("input"), ensure_ascii=False)
        for ref, names in names_of.items():
            if found[ref]["seen"] is None and any(name in result for name in names):
                found[ref]["seen"] = number
            if found[ref]["opened"] is None and any(name in arguments for name in names):
                found[ref]["opened"] = number
        if (
            resolver is not None
            and any(found[ref]["seen"] is None for ref in pages.values())
            and "[[" in result
        ):
            for stem in linked_pages(result, vault, resolver) & pages.keys():
                if found[pages[stem]]["seen"] is None:
                    found[pages[stem]]["seen"] = number
    return found


def suggested(found: dict[str, dict]) -> str:
    """A first guess at the class, from the marks alone; the person reading the trace decides."""
    if any(m["seen"] is None and m["opened"] is None for m in found.values()):
        return "a"
    if any(m["opened"] is None for m in found.values()):
        return "b"
    return "c"


def _clip(text: str, width: int) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= width else flat[: width - 3] + "..."


def show(
    run_dir: Path,
    case: dict,
    arm: str,
    *,
    vault: Path | None = None,
    width: int = 160,
    verdict: dict | None = None,
) -> str:
    """One case's trace as a person reads it; ``vault`` (the frozen vault) lets the marks read page ids."""
    session_dir = run_dir / "arms" / arm / "sessions" / case["id"]
    session = json.loads((session_dir / "session.json").read_text())
    # The full transcript, not trace.json's excerpts: a reference named past the excerpt still counts.
    full = extract(session_dir / "transcript.jsonl", result_chars=None)
    steps = full["steps"]
    found = marks(steps, case, vault)
    tokens = sum(v for v in (session.get("tokens") or {}).values() if isinstance(v, int))
    lines = [
        f"{case['id']} arm {arm}: {session['status']}, {session['tool_calls']} tool calls, "
        f"{session['seconds']} s, ${session['cost_usd']} ({(session.get('observed') or {}).get('billing', 'unknown')}), "
        f"{tokens} tokens",
        f"question ({case['as_of']}): {_clip(case['turn'], width)}",
        "hooks: "
        + (", ".join(f"{h['event']} ({h['chars']} chars)" for h in full["hooks"]) or "none ran"),
        "decisive references:",
    ]
    refs = list(case["decisive_refs"])
    for n, ref in enumerate(refs, 1):
        m = found[ref]
        lines.append(
            f"  R{n} {ref}  [first named in a result: step {m['seen'] or '-'}; in arguments: step {m['opened'] or '-'}]"
        )
    number = 0
    for step in steps:
        if step["kind"] == "text":
            lines.append(f"     says: {_clip(step['text'], width - 11)}")
            continue
        number += 1
        tags = [
            f"R{n}"
            for n, ref in enumerate(refs, 1)
            if found[ref]["seen"] == number or found[ref]["opened"] == number
        ]
        arguments = _clip(json.dumps(step.get("input"), ensure_ascii=False), width - 30)
        size = step.get("result_chars")
        result = (
            "no result"
            if size is None
            else f"{size} chars{' ERROR' if step.get('is_error') else ''}"
        )
        lines.append(
            f"  {number:>2} {step['tool']} {arguments} -> {result} {' '.join(tags)}".rstrip()
        )
        if step.get("result"):
            lines.append(f"     {_clip(step['result'], width - 5)}")
    lines.append(
        f"answer ({len(session['reply'])} chars): {_clip(session['reply'] or '(none)', width * 3)}"
    )
    lines.append("key facts:")
    for n, fact in enumerate(case["answer_facts"], 1):
        graded = ""
        if verdict:
            graded = next((f" [{f['verdict']}]" for f in verdict["facts"] if f["n"] == n), "")
        lines.append(f"  F{n}{graded} {_clip(fact['fact'], width - 8)}")
    if verdict and all(f["verdict"] == "stated" for f in verdict["facts"]):
        lines.append("first wrong step: none; the judge found every key fact stated")
        return "\n".join(lines)
    guess = suggested(found)
    lines.append("first wrong step: " + "; ".join(f"({k}) {v}" for k, v in CLASSES.items()))
    lines.append(f"suggested from the marks: ({guess}) {CLASSES[guess]}")
    return "\n".join(lines)
