"""Generate and compare all six preview lanes.

Run with the pinned uv and the path to a clean worktree at the merge base:
    uv run python native/check_preview_proposals.py ../evermatter-preview-plain
"""

from __future__ import annotations

import inspect
import json
import os
import random
import string
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from evermatter import bm25, find_results as excerpts
from evermatter.governance import egress

ROOT = Path(__file__).resolve().parents[1]
LANES = ("literal", "stem", "start", "chunk", "rows", "compact")


def invented(rng, count):
    for _ in range(count):
        match, other = ("".join(rng.choices(string.ascii_lowercase, k=8)) for _ in range(2))
        query = f"{match} {other}" if rng.randrange(3) else match
        label = f"{other} {match}" if rng.randrange(2) else f"zövrel {other}"
        tail = f"{match} " + " ".join(rng.choices(("pévran", "dròvel", "velnor"), k=20))
        padding = "q" * rng.randrange(25, 260)
        target = f"mr/{other}/" + "t" * rng.randrange(30, 440)
        case = rng.randrange(15)
        forms = (
            f"[{label}]({target})",
            f"[[{target}|{label}]]",
            f"https://a.example/{target}",
            f"[![{label}](a)]({target})",
            f"`[{label}]({target})`",
            f"[{label}\n\n{match}]({target})",
            f"[{label}](a(b(c)d)e)",
            f"[{label}]({'g' * 5000})",
            f"[{label}]({target}",
            f"[{label}]({target})",
            f"[{label}](Notes/{'İ' * 18}{other}/{'q' * 300})",
            f"[[an opening|alven {other}]]",
            f"[{label}](s)",
            f"<https://a.example/{target}>",
            f"[{label}](a(b)c)",
        )
        before = f"{match} {padding} "
        if case in (2, 10, 12) and rng.randrange(2):
            before = f"… {padding} "
        if case == 9:
            before = f"{match}" + " " * 5000
        if case == 13:
            before = "\u0345 "
            tail = ""
        if case == 14:
            before = f"```\n[[{match}]]\n```\n{before}"
        gap = "   " if case == 11 else rng.choice((" ", " \t ", "\n"))
        body = (before + forms[case] + gap + tail).strip()
        chunk = f"{other}]] {tail}" if case == 11 else body
        title = f"{match} {other}"
        yield body, query, title, chunk


def python_previews(case):
    body, query, title, chunk = case
    page = SimpleNamespace(
        body=body, search_body=body, body_stripped=body.strip(), body_norm=body.strip().lower(),
        title=title, title_norm=title.lower(),
    )
    splice = "whole_links" in inspect.signature(excerpts.make_excerpt).parameters
    options = {"whole_links": True} if splice else {}
    return [
        excerpts.make_excerpt(page, query, **options),
        excerpts.stem_anchored_excerpt(page, query, **options),
        excerpts.make_excerpt(page, "", **options),
        excerpts.semantic_excerpt(page, query, chunk, None, **options),
        (excerpts.collapsed_excerpt(body, query, **options) if splice
         else excerpts.collapse(body)[:excerpts.EXCERPT_MAX_LEN]),
        (excerpts.compact_excerpt(body, egress.COMPACT_HIT_EXCERPT_MAX, query) if splice
         else egress._excerpt_of(body, egress.COMPACT_HIT_EXCERPT_MAX)),
    ]


def dump_python(source, target):
    with open(source, encoding="utf-8") as records, open(target, "w", encoding="utf-8") as out:
        for record in records:
            print(json.dumps(python_previews(json.loads(record))), file=out)


def matching(text, query):
    """Count the literal occurrences and indexed stems of each generated query word."""
    plain = (text or "").lower()
    stems = Counter(bm25.tokenize(text or ""))
    return [(plain.count(word), stems[bm25.stem_word(word)]) for word in query.split()]


def compare(cases, baseline, python, rust):
    changed, violations = Counter(), Counter()
    streams = [path.open(encoding="utf-8") for path in (baseline, python, rust)]
    try:
        for number, (case, base, py, native) in enumerate(zip(cases, *streams, strict=True), 1):
            for lane, plain, shown, engine in zip(LANES, *map(json.loads, (base, py, native)), strict=True):
                changed[lane] += shown != plain
                query = case[1] if lane != "start" else ""
                for implementation, preview in (("Python", shown), ("Rust", engine)):
                    before, after = matching(plain, query), matching(preview, query)
                    if any(a < b or c < d for (a, c), (b, d) in zip(after, before, strict=True)):
                        violations[lane, implementation, "matches"] += 1
                    if any(c.isalnum() for c in plain or "") and not any(c.isalnum() for c in preview or ""):
                        violations[lane, implementation, "readability"] += 1
                if shown != engine:
                    kind = (lane, "Python/Rust", "bytes")
                    if not violations[kind]:
                        print(f"First {lane} difference at {number}: {case!r}\n{shown!r}\n{engine!r}")
                    violations[kind] += 1
    finally:
        for stream in streams:
            stream.close()
    for lane in LANES:
        print(f"{lane:7} {changed[lane]:5} trims {len(cases) - changed[lane]:5} plain")
    print(f"{len(cases)} cases, {len(cases) * len(LANES)} previews per engine, {sum(violations.values())} violations")
    if violations:
        raise SystemExit(dict(violations))


def main(plain_root):
    base = subprocess.check_output(["git", "merge-base", "1b06296ef7", "origin/main"], cwd=ROOT, text=True).strip()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=plain_root, text=True).strip()
    if revision != base or subprocess.check_output(["git", "status", "--porcelain", "-uno"], cwd=plain_root):
        raise SystemExit(f"The plain worktree must be clean at {base}")
    cases = list(invented(random.Random(4524), 20_000))
    target = ROOT / "native/read-engine/target"
    target.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as folder:
        source, baseline, python, rust = [Path(folder) / name for name in ("cases", "plain", "python", "rust")]
        source.write_text("".join(json.dumps(case) + "\n" for case in cases), encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=str(plain_root / "src"))
        subprocess.run([sys.executable, __file__, "--dump", source, baseline], env=env, check=True)
        dump_python(source, python)
        env = dict(os.environ, EVERMATTER_PREVIEW_INPUT=str(source), EVERMATTER_PREVIEW_OUTPUT=str(rust))
        subprocess.run([
            "cargo", "test", "--locked", "--manifest-path", str(ROOT / "native/read-engine/Cargo.toml"),
            "write_generated_preview_lanes",
        ], env=env, cwd=ROOT, check=True)
        compare(cases, baseline, python, rust)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--dump":
        dump_python(*sys.argv[2:])
    else:
        main(Path(sys.argv[1]).resolve())
