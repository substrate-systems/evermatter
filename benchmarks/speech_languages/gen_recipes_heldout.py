#!/usr/bin/env python3
"""Generate a held-out run's recipes and the language-screen recipe.

`RUNS` holds each held-out run's name, seed and the earlier recipes it excludes; run 2's
entry reproduces `recipes-heldout-2.json`. The recipe shape stays data: FLEURS configs, utterance counts and per-case seeds. The
harness's own `select_utterances` makes the deterministic sentence picks at build time;
this generator's supply check runs that selection over the cached TSVs without decoding
or building audio.
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run  # noqa: E402
import spent_ids as spent_ids_module  # noqa: E402

SCREEN_SEED = 20261208
SCREEN_SEED0 = SCREEN_SEED * 100
DEFAULT_RELATIVES = HERE / "close_relatives.json"


@dataclasses.dataclass(frozen=True)
class HeldoutRun:
    """One held-out run's draw. `earlier` names the recipe files whose case ids, per-category
    languages and sentence ids this run may not reuse; the screen's picks join the exclude
    list separately (`cmd_heldout`)."""

    name: str
    ordinal: str
    prefix: str
    seed: int
    earlier: tuple[str, ...]

    @property
    def seed0(self) -> int:
        return self.seed * 100


# A run's seed is fixed here before its draw and never changes afterwards.
RUNS = {
    "heldout-2": HeldoutRun("heldout-2", "Second", "h2", 20261207,
                            ("recipes-dev.json", "recipes-heldout.json", "recipes-mono-long.json")),
    "heldout-3": HeldoutRun("heldout-3", "Third", "h3", 20261209,
                            ("recipes-dev.json", "recipes-heldout.json", "recipes-mono-long.json",
                             "recipes-heldout-2.json")),
    "heldout-4": HeldoutRun("heldout-4", "Fourth", "h4", 20261210,
                            ("recipes-dev.json", "recipes-heldout.json", "recipes-mono-long.json",
                             "recipes-heldout-2.json", "recipes-heldout-3.json")),
}

# config -> Whisper language code where the first config component is not the code.
LANG = {"nb_no": "no", "cmn_hans_cn": "zh", "yue_hant_hk": "yue", "jv_id": "jw"}
NOWORDSPACE = {"cmn_hans_cn", "ja_jp", "yue_hant_hk", "th_th", "lo_la", "km_kh", "my_mm"}

# large-v3's language codes. CLI use refreshes this from faster-whisper when installed;
# the fallback keeps the data dependency explicit for tests and offline review.
WHISPER_LANGUAGES = {
    "af", "am", "ar", "as", "az", "ba", "be", "bg", "bn", "bo", "br", "bs", "ca",
    "cs", "cy", "da", "de", "el", "en", "es", "et", "eu", "fa", "fi", "fo", "fr",
    "gl", "gu", "ha", "haw", "he", "hi", "hr", "ht", "hu", "hy", "id", "is", "it",
    "ja", "jw", "ka", "kk", "km", "kn", "ko", "la", "lb", "ln", "lo", "lt", "lv",
    "mg", "mi", "mk", "ml", "mn", "mr", "ms", "mt", "my", "ne", "nl", "nn", "no",
    "oc", "pa", "pl", "ps", "pt", "ro", "ru", "sa", "sd", "si", "sk", "sl", "sn",
    "so", "sq", "sr", "su", "sv", "sw", "ta", "te", "tg", "th", "tk", "tl", "tr",
    "tt", "uk", "ur", "uz", "vi", "yi", "yo", "yue", "zh",
}


def whisper_code(config: str) -> str:
    return LANG.get(config, config.split("_")[0])


def model_languages() -> set[str]:
    try:
        from faster_whisper.tokenizer import _LANGUAGE_CODES  # noqa: PLC2701
    except Exception:  # noqa: BLE001 - the pinned eval environment carries faster-whisper; this is only a fallback
        return set(WHISPER_LANGUAGES)
    return set(_LANGUAGE_CODES)


def speech(config: str, utterances: int, **extra) -> dict:
    part = {"type": "speech", "config": config, "split": "test", "utterances": utterances,
            "language": whisper_code(config)}
    if config in NOWORDSPACE:
        part["wer"] = False
    part.update(extra)
    return part


def noise(kind: str, seconds: int, level_db: int) -> dict:
    return {"type": "noise", "kind": kind, "seconds": seconds, "level_db": level_db}


def read_json_list(path: Path, what: str) -> list[str]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, list) or not value or not all(isinstance(x, str) for x in value):
        run.fail(f"{path}: {what} must be a non-empty JSON list of strings")
    if len(value) != len(set(value)):
        run.fail(f"{path}: {what} repeats an entry")
    return value


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_earlier_recipes(spec: HeldoutRun) -> list[dict]:
    return [load_json(HERE / name) for name in spec.earlier]


def earlier_case_ids(earlier_recipes: list[dict]) -> set[str]:
    return {case["id"] for recipes in earlier_recipes for case in recipes.get("cases", [])}


def earlier_category_languages(earlier_recipes: list[dict], category: str) -> set[str]:
    used = set()
    for recipes in earlier_recipes:
        for case in recipes.get("cases", []):
            if case.get("category") != category:
                continue
            for part in case.get("parts", []):
                if part.get("type") == "speech":
                    used.add(whisper_code(part["config"]))
    return used


class CaseFactory:
    def __init__(self, seed0: int, forbidden_ids: set[str]):
        self.seed0 = seed0
        self.forbidden_ids = set(forbidden_ids)
        self.used_ids = set()
        self.seq = 0

    def fresh_id(self, base: str) -> str:
        if base not in self.forbidden_ids and base not in self.used_ids:
            return base
        number = 2
        while f"{base}-{number}" in self.forbidden_ids or f"{base}-{number}" in self.used_ids:
            number += 1
        return f"{base}-{number}"

    def case(self, case_id: str, category: str, gap_seconds: float, parts: list[dict]) -> dict:
        self.seq += 1
        fresh = self.fresh_id(case_id)
        self.used_ids.add(fresh)
        return {"id": fresh, "category": category, "gap_seconds": gap_seconds,
                "seed": self.seed0 + self.seq, "parts": parts}


def shuffled(values, rng: random.Random):
    result = list(values)
    rng.shuffle(result)
    return result


def take_pairs(pairs: list[tuple[str, str]], count: int, rng: random.Random) -> list[tuple[str, str]]:
    """Take distinct pairs, first covering languages where the count allows it."""
    ordered = shuffled(pairs, rng)
    if len(ordered) < count:
        run.fail(f"need at least {count} distinct language pairs; only {len(ordered)} are available")
    selected, deferred, covered = [], [], set()
    for pair in ordered:
        if len(selected) < count and (pair[0] not in covered or pair[1] not in covered):
            selected.append(pair)
            covered.update(pair)
        else:
            deferred.append(pair)
    for pair in deferred:
        if len(selected) == count:
            break
        selected.append(pair)
    return selected[:count]


def unordered_pairs(configs: list[str]) -> list[tuple[str, str]]:
    return list(itertools.combinations(configs, 2))


def ordered_pairs(configs: list[str]) -> list[tuple[str, str]]:
    return [(a, b) for a in configs for b in configs if a != b]


def repeated_draw(configs: list[str], count: int, rng: random.Random) -> list[str]:
    out = []
    while len(out) < count:
        out += shuffled(configs, rng)
    return out[:count]


def fresh_language_configs(configs: list[str], earlier_recipes: list[dict], category: str) -> list[str]:
    spent_languages = earlier_category_languages(earlier_recipes, category)
    return [config for config in configs if whisper_code(config) not in spent_languages]


def closest_relative_in_allow(config: str, allow: list[str], relatives: dict) -> str | None:
    allowed = set(allow)
    for relative in relatives.get(config, []):
        if relative in allowed:
            return relative
    return None


def long_monolingual_configs(configs: list[str], earlier_recipes: list[dict], relatives: dict,
                             languages: set[str], rng: random.Random) -> list[str]:
    candidates = []
    for config in fresh_language_configs(configs, earlier_recipes, "monolingual_long"):
        relative = closest_relative_in_allow(config, configs, relatives)
        if relative is not None and whisper_code(relative) in languages:
            candidates.append(config)
    candidates = shuffled(candidates, rng)
    if len(candidates) < 3:
        run.fail("fewer than 3 allowed long-monolingual languages are fresh and have a close relative in the allow list")
    return candidates[:3]


def alternating_parts(first: str, second: str, utterances_each: int) -> list[dict]:
    return [speech(first if index % 2 == 0 else second, 1) for index in range(2 * utterances_each)]


def make_heldout_recipes(allow: list[str], relatives: dict, languages: set[str], *, spec: HeldoutRun,
                         earlier_recipes: list[dict], exclude: list[dict],
                         left_out: dict[str, set[str]] | None = None) -> dict:
    """One held-out run's recipe data. Every speech config comes from `allow`.

    `left_out` maps a category to the configs whose utterances cannot supply it (`draw_supplied`).
    """
    left_out = left_out or {}
    if len(allow) < 12:
        run.fail(f"the {spec.name} draw needs at least 12 allowed FLEURS configs for 60 distinct rapid pairs")
    h = spec.prefix

    def pool(category: str) -> list[str]:
        return [config for config in allow if config not in left_out.get(category, set())]

    rng = random.Random(spec.seed)
    factory = CaseFactory(spec.seed0, earlier_case_ids(earlier_recipes))
    cases = []

    for first, second in take_pairs(unordered_pairs(pool("sustained")), 12, rng):
        cases.append(factory.case(f"{h}-sustained-{whisper_code(first)}-{whisper_code(second)}",
                                  "sustained", 1.0, [speech(first, 6), speech(second, 6)]))
    for first, second in take_pairs(unordered_pairs(pool("quiet_second")), 10, rng):
        cases.append(factory.case(f"{h}-quiet-{whisper_code(first)}-{whisper_code(second)}",
                                  "quiet_second", 1.0, [speech(first, 6), speech(second, 6, gain_db=-18)]))
    for config in repeated_draw(pool("monolingual"), 20, rng):
        cases.append(factory.case(f"{h}-mono-{whisper_code(config)}", "monolingual", 0.8,
                                  [speech(config, 12)]))

    split_patterns = [(5, 4), (3, 6), (6, 4), (4, 5)]
    for index, (majority, minority) in enumerate(take_pairs(ordered_pairs(pool("minority")), 60, rng), 1):
        before, after = split_patterns[(index - 1) % len(split_patterns)]
        cases.append(factory.case(f"{h}-minority-{whisper_code(majority)}-{whisper_code(minority)}-{index}",
                                  "minority", 0.8,
                                  [speech(majority, before), speech(minority, 1, max_seconds=9),
                                   speech(majority, after)]))

    for index, (first, second) in enumerate(take_pairs(unordered_pairs(pool("rapid")), 60, rng), 1):
        cases.append(factory.case(f"{h}-rapid-{whisper_code(first)}-{whisper_code(second)}-{index}",
                                  "rapid", 0.5, alternating_parts(first, second, 6)))

    cases.append(factory.case(f"{h}-noise-white-only", "noise", 0.8,
                              [noise("white", 110, -30)]))
    cases.append(factory.case(f"{h}-noise-pink-only", "noise", 0.8,
                              [noise("pink", 110, -26)]))
    noise_languages = shuffled(pool("noise"), rng)
    first_three, second_three = noise_languages[:3], noise_languages[3:6]
    for configs3, kinds in ((first_three, ("pink", "white")), (second_three, ("white", "pink"))):
        a, b, c = configs3
        cases.append(factory.case(
            f"{h}-noise-between-{whisper_code(a)}-{whisper_code(b)}-{whisper_code(c)}", "noise", 0.8,
            [speech(a, 4), noise(kinds[0], 25, -30), speech(b, 4), noise(kinds[1], 20, -35),
             speech(c, 4)]))

    for config in long_monolingual_configs(pool("monolingual_long"), earlier_recipes, relatives, languages, rng):
        cases.append(factory.case(f"{h}-monolong-{whisper_code(config)}", "monolingual_long", 1.0,
                                  [speech(config, 50)]))

    lowconf_fresh = fresh_language_configs(pool("switch_lowconf"), earlier_recipes, "switch_lowconf")
    if len(lowconf_fresh) < 2:
        run.fail("fewer than 2 allowed languages are fresh to the low-confidence switch category")
    for host, low in take_pairs(ordered_pairs(lowconf_fresh), 2, rng):
        cases.append(factory.case(f"{h}-lowconf-{whisper_code(host)}-{whisper_code(low)}-x2",
                                  "switch_lowconf", 1.0,
                                  [speech(host, 4), speech(low, 4), speech(host, 4), speech(low, 4)]))

    return {
        "name": spec.name,
        "description": (f"{spec.ordinal} held-out run: FLEURS test split, seed {spec.seed}, languages "
                        "restricted to the language screen's allow list. `exclude` lists spent "
                        "sentence ids and the screen recipe's picks."),
        "utterance_seconds": {"min": 6, "max": 20},
        "exclude": exclude,
        "left_out": {category: sorted(found) for category, found in sorted(left_out.items())},
        "cases": cases,
    }


def draw_supplied(allow: list[str], relatives: dict, languages: set[str], *, spec: HeldoutRun,
                  earlier_recipes: list[dict], exclude: list[dict], tables_for) -> dict:
    """Draw the recipe; a config that cannot supply a category leaves that category, and the draw repeats.

    The screen and the earlier runs spend utterances, so a small `test` split can run out of one length
    window. Each repeat starts from the same seed, so the result stays deterministic, and the recipe's
    `left_out` names every config a category lost. A config leaves a category at most once, so the loop ends.
    """
    left_out: dict[str, set[str]] = {}
    while True:
        recipes = make_heldout_recipes(allow, relatives, languages, spec=spec,
                                       earlier_recipes=earlier_recipes, exclude=exclude, left_out=left_out)
        try:
            supply_check(recipes, tables_for(recipes))
            return recipes
        except run.SupplyShort as short:
            category = next(case["category"] for case in recipes["cases"] if case["id"] == short.case_id)
            if short.config in left_out.get(category, set()):
                raise
            left_out.setdefault(category, set()).add(short.config)
            print(f"{short.config} cannot supply {category}; left out of that category, drawing again")


def screen_case_id(config: str, number: int, used: set[str]) -> str:
    base = f"screen-{whisper_code(config)}-{number}"
    if base not in used:
        return base
    base = f"screen-{config}-{number}"
    if base not in used:
        return base
    suffix = 2
    while f"{base}-{suffix}" in used:
        suffix += 1
    return f"{base}-{suffix}"


def make_screen_recipes(candidates: list[str], exclude: list[dict]) -> dict:
    """Eight single-utterance monolingual cases per candidate config, seed 20261208."""
    cases = []
    used = set()
    seq = 0
    for config in candidates:
        for number in range(1, 9):
            seq += 1
            case_id = screen_case_id(config, number, used)
            used.add(case_id)
            cases.append({"id": case_id, "category": "screen", "gap_seconds": 0.8,
                          "seed": SCREEN_SEED0 + seq, "parts": [speech(config, 1)]})
    return {
        "name": "screen",
        "description": ("Language screen for the second held-out run: eight single-utterance "
                        "FLEURS test clips per candidate language, seed 20261208."),
        "utterance_seconds": {"min": 6, "max": 20},
        "exclude": exclude,
        "cases": cases,
    }


def spent_entries(root: Path, names=spent_ids_module.SPENT) -> list[dict]:
    spent = spent_ids_module.spent_ids(root, names)
    return [{"config": config, "sentence_id": sentence_id,
             "reason": "spent by " + "+".join(sorted(names))}
            for (config, sentence_id), names in sorted(spent.items())]


def speech_pairs(recipes: dict) -> set[tuple[str, str]]:
    return {(part["config"], part["split"]) for case in recipes["cases"]
            for part in case["parts"] if part["type"] == "speech"}


def load_tables(recipes: dict, root: Path) -> dict:
    sources = {}
    return {pair: run.read_tsv(run.fetch(f"data/{pair[0]}/{pair[1]}.tsv", root, sources))
            for pair in sorted(speech_pairs(recipes))}


def supply_check(recipes: dict, tables: dict) -> dict:
    """Run the harness's deterministic pick over cached TSVs; no audio is fetched or decoded."""
    plan = run.select_utterances(recipes, tables)
    run.check_no_excluded(recipes, plan)
    return plan


def plan_entries(recipes: dict, plan: dict, reason: str) -> list[dict]:
    entries = []
    for case in recipes["cases"]:
        for part, chosen in zip(case["parts"], plan[case["id"]], strict=True):
            if part["type"] != "speech":
                continue
            entries += [{"config": part["config"], "sentence_id": utterance.sentence_id,
                         "reason": reason} for utterance in chosen]
    return entries


def merge_exclude(*groups: list[dict]) -> list[dict]:
    merged = {}
    for entries in groups:
        for entry in entries:
            key = (entry["config"], int(entry["sentence_id"]))
            merged.setdefault(key, {"config": entry["config"], "sentence_id": int(entry["sentence_id"]),
                                    "reason": entry.get("reason", "spent")})
    return [merged[key] for key in sorted(merged)]


def cmd_screen(args: argparse.Namespace) -> None:
    candidates = read_json_list(Path(args.candidates), "the candidate list")
    root = Path(args.root)
    spent = spent_entries(root)
    recipes = make_screen_recipes(candidates, spent)
    tables = load_tables(recipes, root)
    supply_check(recipes, tables)
    run.dump_json(Path(args.out), recipes)
    print(f"wrote {args.out}: {len(recipes['cases'])} screen cases over {len(candidates)} configs")


def cmd_heldout(args: argparse.Namespace) -> None:
    spec = RUNS[args.run]
    allow = read_json_list(Path(args.allow), "the allow list")
    relatives = load_json(Path(args.relatives))
    if not isinstance(relatives, dict) or not all(isinstance(v, list) for v in relatives.values()):
        run.fail(f"{args.relatives}: the relatives map must be a JSON object of config -> list")
    root = Path(args.root)
    spent = spent_entries(root, spec.earlier)

    screen_path = Path(args.screen)
    screen_recipes = run.load_recipes(screen_path)
    screen_tables = load_tables(screen_recipes, root)
    screen_plan = supply_check(screen_recipes, screen_tables)
    screen_used = plan_entries(screen_recipes, screen_plan, "used by the language screen")
    exclude = merge_exclude(spent, screen_used)

    recipes = draw_supplied(allow, relatives, model_languages(), spec=spec,
                            earlier_recipes=load_earlier_recipes(spec), exclude=exclude,
                            tables_for=lambda drawn: load_tables(drawn, root))
    out = Path(args.out or HERE / f"recipes-{spec.name}.json")
    run.dump_json(out, recipes)
    print(f"wrote {out}: {len(recipes['cases'])} cases; exclude holds {len(exclude)} sentence ids")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    heldout = commands.add_parser("heldout", help="write a held-out run's recipes-<run>.json")
    heldout.add_argument("--run", required=True, choices=sorted(RUNS), help="which held-out run to draw")
    heldout.add_argument("--allow", required=True, help="JSON list of FLEURS configs that passed the screen")
    heldout.add_argument("--relatives", default=str(DEFAULT_RELATIVES),
                         help="JSON object of config -> close-relative configs")
    heldout.add_argument("--screen", required=True,
                         help="recipes-screen.json; its deterministic picks join the exclude list")
    heldout.add_argument("--root", default=str(run.DEFAULT_ROOT), help="FLEURS download cache root")
    heldout.add_argument("--out", help="recipe file to write (default: recipes-<run>.json beside this script)")
    heldout.set_defaults(handler=cmd_heldout)

    screen = commands.add_parser("screen", help="write recipes-screen.json")
    screen.add_argument("--candidates", required=True, help="JSON list of candidate FLEURS configs")
    screen.add_argument("--root", default=str(run.DEFAULT_ROOT), help="FLEURS download cache root")
    screen.add_argument("--out", default=str(HERE / "recipes-screen.json"))
    screen.set_defaults(handler=cmd_screen)

    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
