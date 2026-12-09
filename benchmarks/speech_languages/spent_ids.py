#!/usr/bin/env python3
"""Regenerate the `exclude` list of a recipe file from the earlier builds' utterance picks.

A sentence id an earlier build used is spent: a later held-out set may not read it again
(protocol-heldout-2.md section 2 item 2). This script runs the harness's own
`select_utterances` over each earlier recipe against its FLEURS TSVs — the same picks the
builds made — and writes every (config, sentence_id) it found into the target recipe's
`exclude`, keeping the recipe's hand-written entries. Run it before `run.py build`:

    spent_ids.py [--root /tmp/speech-languages/fleurs] [--out recipes-heldout-2.json]

`--root` is the FLEURS download root run.py uses; TSVs are fetched through its `fetch`, so
the manifest sha of the earlier builds stays the source of truth. `--print` only lists the
ids and changes nothing.
"""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run  # noqa: E402

#: The earlier recipe files whose picks the second run excludes, in the order they were built.
#: gen_recipes_heldout.py's RUNS names each later run's own list.
SPENT = ("recipes-dev.json", "recipes-heldout.json", "recipes-mono-long.json")
TARGET = HERE / "recipes-heldout-2.json"


def spent_ids(root: Path, names=SPENT) -> dict[tuple[str, int], set[str]]:
    """(config, sentence_id) -> the recipe names that picked it, for every build in `names`.

    The held-out generator passes its run's own earlier recipes; the default is run 2's.
    """
    seen: dict[tuple[str, int], set[str]] = {}
    sources: dict[str, str] = {}
    for name in names:
        path = HERE / name
        recipes = run.load_recipes(path)
        pairs = sorted(
            {(part["config"], part["split"]) for case in recipes["cases"]
             for part in case["parts"] if part["type"] == "speech"}
        )
        tables = {
            pair: run.read_tsv(run.fetch(f"data/{pair[0]}/{pair[1]}.tsv", root, sources))
            for pair in pairs
        }
        plan = run.select_utterances(recipes, tables)
        for case in recipes["cases"]:
            for part, chosen in zip(case["parts"], plan[case["id"]], strict=True):
                for utterance in chosen or []:
                    key = (part["config"], utterance.sentence_id)
                    seen.setdefault(key, set()).add(recipes["name"])
    return seen


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(run.DEFAULT_ROOT),
                        help="FLEURS download root (default: %(default)s)")
    parser.add_argument("--out", default=str(TARGET), help="recipe file to update in place")
    parser.add_argument("--print", action="store_true",
                        help="list the spent ids without editing the recipe")
    args = parser.parse_args()

    seen = spent_ids(Path(args.root))
    entries = [
        {"config": config, "sentence_id": sid,
         "reason": "spent by " + "+".join(sorted(names))}
        for (config, sid), names in sorted(seen.items())
    ]
    if args.print:
        for e in entries:
            print(f"{e['config']}\t{e['sentence_id']}\t{e['reason']}")
        print(f"{len(entries)} spent (config, sentence id) pairs", file=sys.stderr)
        return

    out = Path(args.out)
    recipes = json.loads(out.read_text(encoding="utf-8"))
    keep = [e for e in recipes.get("exclude", [])
            if (e["config"], int(e["sentence_id"])) not in seen]
    recipes["exclude"] = keep + entries
    run.dump_json(out, recipes)
    print(f"{out.name}: exclude holds {len(recipes['exclude'])} entries "
          f"({len(keep)} kept, {len(entries)} spent)")


if __name__ == "__main__":
    main()
