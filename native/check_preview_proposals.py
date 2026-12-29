"""Generate and compare all six preview lanes.

Each preview is compared with the plain cut of the same text, which the worker makes for a caller
whose previews keep their cuts, and with the engine's preview. Run with the pinned uv:
    uv run python native/check_preview_proposals.py
"""

from __future__ import annotations

import json
import os
import random
import string
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from evermatter import bm25
from evermatter import find_results as excerpts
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


def python_previews(case, whole_links):
    """The six previews of a case; without `whole_links`, the plain cuts."""
    body, query, title, chunk = case
    page = SimpleNamespace(
        body=body, search_body=body, body_stripped=body.strip(), body_norm=body.strip().lower(),
        title=title, title_norm=title.lower(),
    )
    options = {"whole_links": whole_links}
    return [
        excerpts.make_excerpt(page, query, **options),
        excerpts.stem_anchored_excerpt(page, query, **options),
        excerpts.make_excerpt(page, "", **options),
        excerpts.semantic_excerpt(page, query, chunk, None, **options),
        excerpts.collapsed_excerpt(body, query, **options),
        excerpts.compact_excerpt(body, egress.COMPACT_HIT_EXCERPT_MAX, query if whole_links else None),
    ]


def matching(text, query):
    """Whether each generated query word stands in the text, by its letters and by its indexed stem."""
    plain, stems = (text or "").lower(), set(bm25.tokenize(text or ""))
    return [(word in plain, bm25.stem_word(word) in stems) for word in query.split()]


def compare(cases, rust):
    changed, violations = Counter(), Counter()
    with rust.open(encoding="utf-8") as served:
        for number, (case, native) in enumerate(zip(cases, served, strict=True), 1):
            previews = (python_previews(case, False), python_previews(case, True), json.loads(native))
            for lane, plain, shown, engine in zip(LANES, *previews, strict=True):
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
    for lane in LANES:
        print(f"{lane:7} {changed[lane]:5} trims {len(cases) - changed[lane]:5} plain")
    print(f"{len(cases)} cases, {len(cases) * len(LANES)} previews per engine, {sum(violations.values())} violations")
    if violations:
        raise SystemExit(dict(violations))


def main():
    cases = list(invented(random.Random(4524), 20_000))
    target = ROOT / "native/read-engine/target"
    target.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as folder:
        source, rust = Path(folder) / "cases", Path(folder) / "rust"
        source.write_text("".join(json.dumps(case) + "\n" for case in cases), encoding="utf-8")
        env = dict(os.environ, EVERMATTER_PREVIEW_INPUT=str(source), EVERMATTER_PREVIEW_OUTPUT=str(rust))
        subprocess.run([
            "cargo", "test", "--locked", "--manifest-path", str(ROOT / "native/read-engine/Cargo.toml"),
            "write_generated_preview_lanes",
        ], env=env, cwd=ROOT, check=True)
        compare(cases, rust)


if __name__ == "__main__":
    main()
