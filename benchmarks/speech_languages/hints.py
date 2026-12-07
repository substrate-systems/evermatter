"""Speech vocabulary hints evaluation (design decision 7): build cases, run an engine over their arms, score.

    build  hints-dev.json -> Earnings-21 speaker turns and FLEURS cases -> WAVs + truth JSON + manifest
           `build --set heldout` builds the held-out list once, only with --heldout-protocol <path>
    pack   how many true terms survive packing, per engine: needs the tokenizer, never decodes
    run    one engine over the cases and arms -> one JSONL (the product's own decode, hints passed to it)
           `run --members` decodes the no-hints arm only: the stage that feeds the other dispatches' channel priors
    score  case directory + run files -> per-case rows and per-arm summaries (decides nothing)
    pool   the score files of several shards -> one summary
    terms  the language-term rule's pick for a text file, without a decode

The held-out list is refused here: the held-out protocol builds it once, after the development gates are fixed.
See README.md ("Hints dimension") for the method, licences and the dispatch.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import platform
import random
import sys
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import regex

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # `python -I` drops the script's own folder
import hints_corpus  # noqa: E402
import hints_score  # noqa: E402
import hints_vault  # noqa: E402
import product_arm  # noqa: E402
import run  # noqa: E402

NAMES_FILE = "names.json"  # next to the cases: every call's names and turns, for distractors and the channels
TERM_ARMS = ("none", "true", "vocabulary-scoped", "true+distractors", "distractors")  # in the product's layer order


@functools.lru_cache(maxsize=1)
def runner_identity() -> dict:
    """The machine a decode ran on: CPU model and logical CPU count from /proc/cpuinfo, and the runner's name.

    Recorded on the run header and on every decode record: a case's arms must come from one runner, and this
    field is how the record shows they did.
    """
    cpu = None
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {"cpu": cpu, "cpus": os.cpu_count(), "name": os.environ.get("RUNNER_NAME") or platform.node() or None}


def load_recipes(path: Path, set_name: str = "dev", heldout_protocol: str | None = None) -> dict:
    recipes = json.loads(path.read_text(encoding="utf-8"))
    split = recipes.get("split")
    if split == "heldout":
        if set_name != "heldout":
            run.fail(f"{path.name} is the held-out list: build it only through the held-out protocol (--set heldout)")
        if heldout_protocol is None or not Path(heldout_protocol).is_file():
            run.fail("--set heldout requires --heldout-protocol <path> naming the frozen protocol file, which must exist")
        return expand_heldout(recipes, path)
    if split != "dev":
        run.fail(f"{path.name}: 'split' must be 'dev'")
    if set_name == "heldout":
        run.fail(f"{path.name}: 'split' is 'dev', not 'heldout'; the held-out list is a different file")
    for key in ("corpus", "labels", "selection", "distractors", "calls", "member_calls", "pool_calls", "language_cases", "channels"):
        if key not in recipes:
            run.fail(f"{path.name}: missing '{key}'")
    return recipes


def expand_heldout(heldout: dict, path: Path) -> dict:
    """The held-out list plus what the protocol's case rules take from the development configuration.

    The list holds only calls and turns. The distractor draw, the term rule, the channels and the channel
    members come from hints-dev.json; the language and noise cases from this directory's held-out FLEURS
    recipes. Development calls are name pool only: their turns are never built and never decoded, so no
    development decode can reach a held-out prior.
    """
    directory = path.parent
    dev = json.loads((directory / "hints-dev.json").read_text(encoding="utf-8"))
    fleurs = json.loads((directory / "recipes-heldout.json").read_text(encoding="utf-8"))
    language_categories = {"sustained", "rapid", "minority", "quiet_second", "switch_lowconf"}
    languages, noise = [], []
    for case in fleurs["cases"]:
        codes = sorted({part["language"] for part in case["parts"] if part.get("type") == "speech"})
        if case["category"] == "noise":
            if not codes:  # a noise-only case is a hints case; noise between speech is not
                noise.append(case["id"])
            continue
        if case["category"] in language_categories:
            if len(codes) < 2:
                run.fail(f"{case['id']} is not bilingual; the held-out language cases need two languages")
            pick = random.Random(f"{dev['distractors']['seed']}:{case['id']}").choice(codes)
            languages.append({"case": case["id"], "terms_language": pick})
    return {
        "name": heldout.get("name", path.stem), "split": "heldout",
        "corpus": heldout["corpus"], "labels": heldout["labels"], "selection": heldout["selection"],
        "distractors": dev["distractors"], "calls": heldout["calls"],
        "member_calls": dev["member_calls"], "pool_calls": sorted(set(dev["calls"]) | set(dev["pool_calls"])),
        "language_cases": {"recipes": "recipes-heldout.json", "terms": dev["language_cases"]["terms"],
                           "cases": languages, "noise_cases": noise},
        "channels": dev["channels"],
    }


def edge_trim(token: str) -> str:
    """The token without punctuation or symbols at either edge; a Unicode category check, no word list."""
    chars = list(token)
    while chars and unicodedata.category(chars[0])[0] in "PS":
        chars.pop(0)
    while chars and unicodedata.category(chars[-1])[0] in "PS":
        chars.pop()
    return "".join(chars)


def locate(words: list[str], term_words: list[str]) -> list[int]:
    """Start positions of a term's words in a word sequence."""
    size = len(term_words)
    return [i for i in range(len(words) - size + 1) if words[i : i + size] == term_words] if size else []


# ----------------------------------------------------------------------------------------- build


def draw_distractors(case_id: str, own: list[dict], reference: list[str], candidates: list[str], seed: int, count: int) -> list[str]:
    """Unspoken names for a case, drawn with a fixed seed from the names of other calls.

    A candidate is never one of the case's own names and never a name the excerpt speaks: the key for
    insertions is that a distractor is unspoken.
    """
    taken = {entry["term"].casefold() for entry in own}
    spoken = {tuple(reference[i : i + n]) for n in range(1, 9) for i in range(len(reference) - n + 1)}
    pool = sorted(
        {c.casefold(): c for c in candidates if c.casefold() not in taken and tuple(run.normalise(c).split()) not in spoken}.values()
    )
    return random.Random(f"{seed}:{case_id}").sample(pool, min(count, len(pool)))


def scoped_terms(call_names: list[dict], seed: int, call: str) -> list[dict]:
    """A call's names in a seeded order: the vocabulary a `match` would scope to this call's recordings.

    `call_names` already holds every tagged name of the call's transcript, deduplicated by the terms' casefold,
    so every case of the call shares one list — the names of its channel, most of them unspoken in the excerpt.
    """
    terms = list(call_names)
    random.Random(f"{seed}:{call}").shuffle(terms)
    return terms


# Unicode line-break classes ID and SA (UAX #14) mark scripts written without spaces between words, such as Han
# or Thai. There a space-split token is a clause, not a word, and a clause would make a sentence prompt.
UNSPACED_SCRIPT = regex.compile(r"[\p{Line_Break=Ideographic}\p{Line_Break=Complex_Context}]")


def terms_language(truth: dict, picked: str) -> str:
    """The language a case takes its terms from: the pick, unless its speech is written without spaces between
    words (UNSPACED_SCRIPT), where words cannot be told apart; then the case's other spoken language."""
    def unspaced(language: str) -> bool:
        return any(UNSPACED_SCRIPT.search(r["reference_text"]) for r in truth["regions"]
                   if r["kind"] == "speech" and r["language"] == language)

    others = sorted({r["language"] for r in truth["regions"] if r["kind"] == "speech"} - {picked})
    if unspaced(picked) and others and not unspaced(others[0]):
        return others[0]
    return picked


def language_terms(truth: dict, language: str, rule: dict) -> list[dict]:
    """A language case's terms: the longest distinct words of its reference in `language`, in order of first mention.

    The words are the case's own reference text, so the key is source truth. Which words count is a length rule
    from the recipe, not a judgement about what a word means.
    """
    first: dict[str, str] = {}
    for region in truth["regions"]:
        if region["kind"] == "speech" and region["language"] == language:
            for raw in region["reference_text"].split():
                word = run.normalise(raw)
                surface = unicodedata.normalize("NFC", edge_trim(raw))
                if UNSPACED_SCRIPT.search(surface):
                    continue
                if word and " " not in word and surface and hints_corpus.speech_hints().term_error(surface) is None:
                    first.setdefault(word, surface)
    eligible = [word for word in first if len(word) >= rule["min_characters"]]
    chosen = set(sorted(eligible, key=lambda word: -len(word))[: rule["max_terms"]])
    return [{"term": surface, "category": "word"} for word, surface in first.items() if word in chosen]


def mentions_of(reference: list[str], terms: list[dict]) -> list[dict]:
    spans = []
    for entry in terms:
        words = run.normalise(entry["term"]).split()
        spans += [{"term": entry["term"], "first": i, "stop": i + len(words)} for i in locate(reference, words)]
    return sorted(spans, key=lambda m: m["first"])


def case_id_of(call: str, turn: int) -> str:
    return f"hints-{call}-t{turn:03d}"


def hints_block(kind: str, terms_language: str | None, terms: list[dict], mentions: list[dict], distractors: list[str],
                call: str | None = None, turn: int | None = None, half: str | None = None,
                draw: dict | None = None, scoped: dict | None = None) -> dict:
    """`draw` records the distractor draw's inputs, so `run --distractor-seeds N` can reproduce and re-draw it;
    `scoped` records the scoped vocabulary the same way."""
    return {"kind": kind, "terms_language": terms_language, "call": call, "turn": turn, "half": half,
            "terms": terms, "mentions": mentions, "distractors": distractors, "draw": draw, "scoped": scoped}


def term_truth(excerpt: hints_corpus.Excerpt, case_id: str, kind: str, half: str | None, distractors: list[str],
               seed: int, draw: dict | None = None, scoped: dict | None = None) -> dict:
    seconds = round(excerpt.seconds, 3)
    return {
        "case_id": case_id, "category": "terms", "seed": seed, "gap_seconds": 0.0, "sample_rate": run.SAMPLE_RATE,
        "clipped_samples": 0, "duration_seconds": seconds,
        "regions": [{"kind": "speech", "language": "en", "config": "earnings21", "split": excerpt.call,
                     "utterance_id": f"{excerpt.call}:{excerpt.turn}", "reference_text": excerpt.reference_text,
                     "start": 0.0, "end": seconds, "scored_wer": True}],
        "hints": hints_block(kind, "en", list(excerpt.terms), list(excerpt.mentions), distractors,
                             excerpt.call, excerpt.turn, half, draw, scoped),
    }


def cmd_build(args: argparse.Namespace) -> None:
    recipes_path = Path(args.recipes).resolve()
    recipes = load_recipes(recipes_path, args.set, args.heldout_protocol)
    out, cache = Path(args.out), Path(args.cache)
    corpus, labels = recipes["corpus"], hints_corpus.load_labels(recipes, recipes_path.parent)
    sources: dict[str, str] = {}
    names: dict[str, list[dict]] = {}
    excerpts: dict[str, dict[int, hints_corpus.Excerpt]] = {}
    planned = {**recipes["calls"], **recipes["member_calls"]}  # the calls whose turns are decoded
    for call in [*planned, *recipes["pool_calls"]]:
        words, turns, categories = hints_corpus.load_call(corpus, call, cache, labels)
        names[call] = hints_corpus.call_names(words, categories)
        for key in ("nlp", "rttm", "tags"):
            rel = hints_corpus.call_files(call)[key]
            sources[rel] = run.sha256_file(hints_corpus.fetch(corpus, rel, cache))
        if call in planned:
            found = hints_corpus.excerpts_of_call(call, words, turns, categories, recipes["selection"])
            if found is None:
                run.fail(f"call {call} no longer maps its speaker turns; the plan was made on other files")
            excerpts[call] = {e.turn: e for e in found}
    pool_names = sorted({entry["term"] for call_names_ in names.values() for entry in call_names_})

    only = set(args.only or [])
    out.mkdir(parents=True, exist_ok=True)
    manifest_cases: dict[str, dict] = {}
    seed = recipes["distractors"]["seed"]
    # Language cases first: the FLEURS build is the part that needs the network the longest.
    lc = recipes["language_cases"]
    languages = {c["case"]: c["terms_language"] for c in lc["cases"]}
    noise_ids = set(lc["noise_cases"])
    wanted = [c["case"] for c in lc["cases"]] + list(lc["noise_cases"])
    wanted = [case for case in wanted if not only or case in only
              or (case in languages and "kind:language" in only) or (case in noise_ids and "kind:noise" in only)]
    fleurs_truths: dict[str, dict] = {}
    if wanted:
        with tempfile.TemporaryDirectory(prefix="hints-fleurs-") as tmp:
            run.cmd_build(argparse.Namespace(recipes=str(recipes_path.parent / lc["recipes"]), root=args.fleurs_root,
                                             out=tmp, only=wanted))
            for case in wanted:
                fleurs_truths[case] = json.loads((Path(tmp) / f"{case}.truth.json").read_text(encoding="utf-8"))
                (out / f"{case}.wav").write_bytes((Path(tmp) / f"{case}.wav").read_bytes())
            fleurs_manifest = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
        sources.update({f"fleurs:{k}": v for k, v in fleurs_manifest["source_files"].items()})
    for case, truth in fleurs_truths.items():
        reference = hints_score.reference_words(truth)
        count = recipes["distractors"]["per_case"]
        if case in languages:
            language = terms_language(truth, languages[case])
            terms = language_terms(truth, language, lc["terms"])
            others = [word for other, t in fleurs_truths.items() if other != case for word in _language_words(t, language, lc["terms"])]
            distractors = draw_distractors(case, terms, reference, others, seed, count)
            truth["hints"] = hints_block("language", language, terms, mentions_of(reference, terms), distractors,
                                         draw={"seed": seed, "count": count, "pool": others,
                                               "excluded": sorted({e["term"].casefold() for e in terms})})
        else:
            distractors = draw_distractors(case, [], reference, pool_names, seed, count)
            truth["hints"] = hints_block("noise", None, [], [], distractors,
                                         draw={"seed": seed, "count": count, "pool": pool_names, "excluded": []})
        _write_case(out, case, truth, manifest_cases)

    for call, turns in sorted(planned.items()):
        member = call in recipes["member_calls"]
        chosen = [t for t in turns if not only or call in only or case_id_of(call, t) in only
                  or f"kind:{'member' if member else 'term'}" in only]
        if not chosen:
            continue
        missing = [t for t in chosen if t not in excerpts[call]]
        if missing:
            run.fail(f"call {call}: planned turns {missing} are no longer eligible; rerun the plan")
        audio = hints_corpus.fetch(corpus, hints_corpus.call_files(call)["audio"], cache)
        sources[hints_corpus.call_files(call)["audio"]] = run.sha256_file(audio)
        samples = hints_corpus.cut_audio(audio, [(excerpts[call][t].start, excerpts[call][t].end) for t in chosen])
        own = [e for t in turns for e in excerpts[call][t].terms]
        for turn, wave in zip(chosen, samples, strict=True):
            excerpt, case = excerpts[call][turn], case_id_of(call, turn)
            half = None if member else "earlier" if turns.index(turn) < (len(turns) + 1) // 2 else "later"
            reference = run.normalise(excerpt.reference_text).split()
            others = [entry["term"] for other, items in names.items() if other != call for entry in items]
            # A member's turns get only the no-hints decode, so it needs no distractors and no vocabulary.
            distractors = [] if member else draw_distractors(case, own, reference, others, seed, recipes["distractors"]["per_case"])
            draw = None if member else {"seed": seed, "count": recipes["distractors"]["per_case"], "pool": others,
                                        "excluded": sorted({e["term"].casefold() for e in own})}
            scoped = None if member else {"seed": seed, "terms": scoped_terms(names[call], seed, call)}
            truth = term_truth(excerpt, case, "member" if member else "term", half, distractors, seed, draw, scoped)
            truth["duration_seconds"] = round(len(wave) / run.SAMPLE_RATE, 3)
            run.write_wav(out / f"{case}.wav", wave)
            _write_case(out, case, truth, manifest_cases)

    run.dump_json(out / NAMES_FILE, {
        "calls": names, "dev_calls": sorted(recipes["calls"]), "member_calls": sorted(recipes["member_calls"]),
        "pool_calls": sorted(recipes["pool_calls"]), "turns": planned, "channels": recipes["channels"],
    })
    run.dump_json(out / "manifest.json", {
        "recipes": recipes["name"],
        "recipes_sha256": run.sha256_file(recipes_path),
        **({"heldout_protocol_sha256": run.sha256_file(Path(args.heldout_protocol))}
           if getattr(args, "heldout_protocol", None) else {}),
        "corpus": {**corpus, "licence": "transcripts CC BY-SA 4.0 (see README); audio is not covered by that statement"},
        "names_sha256": run.sha256_file(out / NAMES_FILE),
        "source_files": dict(sorted(sources.items())),
        "cases": manifest_cases,
    })
    print(f"built {len(manifest_cases)} cases into {out}")


def _language_words(truth: dict, language: str, rule: dict) -> list[str]:
    """Every distinct word of a case's `language` regions that the rule would accept as a term."""
    return [entry["term"] for entry in language_terms(truth, language, {**rule, "max_terms": 10**6})]


def _write_case(out: Path, case: str, truth: dict, manifest_cases: dict) -> None:
    run.dump_json(out / f"{case}.truth.json", truth)
    manifest_cases[case] = {
        "category": truth["category"], "duration_seconds": truth["duration_seconds"],
        "wav_sha256": run.sha256_file(out / f"{case}.wav"), "truth_sha256": run.sha256_file(out / f"{case}.truth.json"),
    }
    print(f"{case:<34} {truth['category']:<12} {truth['duration_seconds']:>7.1f} s", file=sys.stderr)


# ------------------------------------------------------------------------------------------ cases


def load_dir(directory: Path) -> tuple[list[run.Case], str, dict]:
    cases, manifest_sha = run.load_cases(directory)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if run.sha256_file(directory / NAMES_FILE) != manifest["names_sha256"]:
        run.fail(f"{NAMES_FILE} differs from the manifest; rebuild {directory}")
    return cases, manifest_sha, json.loads((directory / NAMES_FILE).read_text(encoding="utf-8"))


def select_cases(cases: list[run.Case], only: list[str] | None) -> list[run.Case]:
    """`only` names case ids, call ids (every excerpt of the call), or `kind:<kind>` for a hints kind."""
    if not only:
        return cases
    wanted = set(only)
    chosen = [c for c in cases if c.case_id in wanted or c.truth["hints"]["call"] in wanted
              or f"kind:{c.truth['hints']['kind']}" in wanted]
    matched = {c.case_id for c in chosen} | {c.truth["hints"]["call"] for c in chosen} \
        | {f"kind:{c.truth['hints']['kind']}" for c in chosen}
    if missing := wanted - matched:
        run.fail(f"no case or call is named {sorted(missing)}")
    return chosen


def term_arms(hints: dict) -> dict[str, tuple]:
    """The case's arms as ranked terms. A case with no true terms (noise) has only the no-hints and distractor arms."""
    from evermatter.speech_hints_catalogue import HintTerm  # the product's own term type

    if hints["kind"] == "member":
        return {"none": ()}  # a member's turns only teach the prior what a no-hints decode gets right
    true = tuple(HintTerm(entry["term"], "recording") for entry in hints["terms"])
    noise = tuple(HintTerm(term, "vocabulary_unscoped") for term in hints["distractors"])
    scoped = tuple(HintTerm(entry["term"], "vocabulary_scoped") for entry in (hints.get("scoped") or {}).get("terms", ()))
    arms = {"none": (), "true": true, "vocabulary-scoped": scoped, "true+distractors": true + noise,
            "distractors": noise}
    return {name: arms[name] for name in TERM_ARMS if arms[name] or name == "none"} if true else {n: arms[n] for n in ("none", "distractors")}


def plan_arm(engine, terms: tuple, pool: str) -> dict:
    """What an arm sends: the packed terms the engine fits, their sha as the decode key, and what was cut.

    Arms whose packed text is identical share one decode, so the key is the text, not the arm.
    """
    from evermatter import speech_hints

    packed = engine.pack(terms)
    key = hashlib.sha256(packed.text.encode()).hexdigest()[:16] if packed.applied else "none"
    return {"key": key, "applied": speech_hints.applied_as_data(packed), "dropped": len(packed.dropped),
            "total": len(terms), "pool": pool, "_terms": packed.applied}


def select_arm_names(wanted: list[str] | None) -> frozenset | None:
    """The term-layer arms `--arms` names, or None when every arm runs. `none` decodes whatever is asked."""
    if not wanted:
        return None
    unknown = sorted(set(wanted) - set(TERM_ARMS))
    if unknown:
        run.fail(f"--arms {unknown}: the term-layer arms are {list(TERM_ARMS)}")
    return frozenset(wanted) | {"none"}


def _selected(arms: dict[str, tuple], arm_names: frozenset | None) -> dict[str, tuple]:
    """The case's arms restricted to the `--arms` selection."""
    return arms if arm_names is None else {name: terms for name, terms in arms.items() if name in arm_names}


# ---------------------------------------------------------------------------- the automatic layer


def channel_order(call: str, others: list[str], seed: int) -> list[str]:
    """The test call, then the other calls in a seeded order: channel n is the first n of them (nested)."""
    shuffled = sorted(others)
    random.Random(f"{seed}:{call}").shuffle(shuffled)
    return [call, *shuffled]


def channel_members(names: dict, call: str) -> list[str]:
    """The test call, then the calls of its largest channel.

    A member is a call whose turns have a no-hints decode, so a call with no cut turns is never one. A channel
    asks for `sizes` calls and holds fewer when too few calls are decodable; the vault record says how many.
    """
    others = [c for c in [*names["dev_calls"], *names["member_calls"]] if c != call]
    return channel_order(call, others, names["channels"]["seed"])[: max(names["channels"]["sizes"])]


def _every_layer_on():
    """The hints policy with every candidate layer on: the evaluation measures the channel prior, which ships off."""
    from evermatter import speech_hints

    restore = product_arm._policy_patch(
        {"layers": {layer: True for layer in speech_hints.HINT_LAYERS}}, section=("hints",)
    )
    speech_hints.hints_policy.cache_clear()

    def restore_policy() -> None:
        restore()
        speech_hints.hints_policy.cache_clear()

    return restore_policy


def prior_for_call(tmp: Path, order: list[str], right: dict[str, set[str]], names: dict[str, list[dict]],
                   sizes: list[int], pages: int) -> dict:
    """The product's catalogue prior for one test call, from a synthetic vault of up to `pages` Entity pages.

    `order` is the channel, the test call first. Each member's note links only the names in `right[member]`,
    the casefolded names that a no-hints decode of that member's turns spelled exactly, as a compiling agent
    would. A name no decode got right has no page and no link, so a true spelling never reaches the vault. A
    name beyond the `pages` first by channel order has no page.
    Returns the resolved terms per channel size, the calls each channel holds, the catalogue's titles and the pages.
    """
    from evermatter import speech_hints_catalogue as catalogue

    call = order[0]
    linked = {member: [e for e in names[member] if e["term"].casefold() in right[member]] for member in order}
    ranked: dict[str, dict] = {}
    for member in order:
        for entry in linked[member]:
            ranked.setdefault(entry["term"].casefold(), entry)
    pages_written = list(ranked.values())[:pages]
    with hints_vault.isolated_vault(tmp) as vault:
        targets = hints_vault.write_entities(vault, pages_written)
        by_casefold = {entry["term"].casefold(): entry["term"] for entry in pages_written}
        for index, member in enumerate(order):
            tags = [f"ch{size}" for size in sizes if index < size]
            source = hints_vault.write_source(vault, f"call-{member}", tags)
            links = [targets[by_casefold[e["term"].casefold()]] for e in linked[member] if e["term"].casefold() in by_casefold]
            if links:
                hints_vault.write_note(vault, f"note-{member}", source, links, index)
        hints_vault.rebuild_graph(vault)
        restore_policy = _every_layer_on()
        try:
            doc = catalogue.build(vault)
            key = catalogue.disclosure_key(vault, f"Knowledge Base/Sources/call-{call}.md")
            resolved = {
                size: catalogue.resolve(doc, {"type": "source", "tags": [f"ch{size}"]}, key).terms for size in sizes
            }
            titles = sorted(e["title"] for e in doc["entities"])
        finally:
            restore_policy()
    return {"terms": resolved, "members": {size: min(size, len(order)) for size in sizes}, "titles": titles,
            "pages": len(pages_written)}


def language_prior(tmp: Path, language: str, groups: list[list[dict]]) -> dict:
    """A channel prior in one language: one note per bilingual case, each linking that case's terms in `language`."""
    from evermatter import speech_hints_catalogue as catalogue

    unique = list({e["term"].casefold(): e for group in groups for e in group}.values())
    with hints_vault.isolated_vault(tmp) as vault:
        targets = hints_vault.write_entities(vault, unique)
        source = hints_vault.write_source(vault, f"words-{language}", ["lang"])
        for index, group in enumerate(groups):
            hints_vault.write_note(vault, f"note-{index}", source, [targets[e["term"]] for e in group], index)
        hints_vault.rebuild_graph(vault)
        restore_policy = _every_layer_on()
        try:
            doc = catalogue.build(vault)
            key = catalogue.disclosure_key(vault, f"Knowledge Base/Sources/words-{language}.md")
            terms = catalogue.resolve(doc, {"type": "source", "tags": ["lang"]}, key).terms
            titles = sorted(e["title"] for e in doc["entities"])
        finally:
            restore_policy()
    return {"terms": terms, "titles": titles, "pages": len(unique)}


# ----------------------------------------------------------------------------------------- engines


class FasterWhisperEngine:
    """The product's faster-whisper configuration: CPU by default, CUDA for the one GPU confirmation run."""

    name = "faster-whisper"

    def __init__(self, threads: int | None, model: str, device: str = "cpu"):
        os.environ["EVERMATTER_ASR_BACKEND"] = "faster-whisper"
        self.session = run.Session(device, model, None, False, None, False, None, threads)

    def pack(self, terms: tuple):
        return self.session.extract.get_transcriber()._pack_hints(self.session.whisper, terms)

    def decode(self, case: run.Case, applied: tuple, label: str) -> dict:
        arm = run.Arm(label, "product decode with hints", lambda s, c, a: product_arm.decode_product(s, c, a, hints=applied, generation=True), product=True)
        return run.run_case(self.session, arm, label, case)


class OnnxEngine:
    """The product's ONNX engine at its shipped decoding policy, with the pinned artifact."""

    name = "onnx"

    def __init__(self, threads: int | None, model: str):
        del model  # the artifact is the product's pinned one
        os.environ["EVERMATTER_ASR_BACKEND"] = "onnx"
        self.session = run.OnnxSession(threads)
        self.session.backend._load()

    def pack(self, terms: tuple):
        packed, _tokens = self.session.backend._pack_hints(terms)
        if packed is None:
            run.fail("the ONNX artifact has no tokenizer.json, so its hints cannot be packed; publish the tokenizer asset")
        return packed

    def decode(self, case: run.Case, applied: tuple, label: str) -> dict:
        backend = self.session.backend
        arm = run.Arm(label, "product ONNX decode with hints",
                      lambda s, c, a: product_arm.decode_onnx(s, c, a, multilingual=backend.supports_per_window, hints=applied, generation=True),
                      product=True, onnx=True)
        return run.run_case(self.session, arm, label, case)


ENGINES = {FasterWhisperEngine.name: FasterWhisperEngine, OnnxEngine.name: OnnxEngine}


def make_engine(name: str, threads: int | None, model: str, device: str = "cpu"):
    if threads is not None:
        os.environ["EVERMATTER_CPU_THREADS"] = str(threads)  # read when the engine loads, the product's own mechanism
    if name == OnnxEngine.name:
        if device != "cpu":
            run.fail("the ONNX engine decodes on CPU only; --device applies to faster-whisper")
        return OnnxEngine(threads, model)
    return FasterWhisperEngine(threads, model, device)


# --------------------------------------------------------------------------------------------- run


class RunFile:
    """The JSONL being written, the decodes a resume may keep and the member decodes seeded from other dispatches."""

    def __init__(self, path: Path, resume: bool):
        self.path, self.decoded, self.done, self.kept, self.seeded, self.plans = path, set(), set(), {}, {}, {}
        self.case_decodes, self.case_nones = {}, {}
        if path.exists():
            if not resume:
                run.fail(f"{path} exists; pass --resume to continue it or choose another file")
            decodes: dict[str, set] = {}
            nones: dict[str, dict] = {}
            for line in path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                if record["record"] == "arms":
                    self.plans[record["case_id"]] = {entry["key"] for entry in record["arms"].values()}
                elif record["record"] == "decode" and record["status"] == "ok":
                    decodes.setdefault(record["case_id"], set()).add(record["key"])
                    if record["key"] == "none":
                        nones[record["case_id"]] = record
            self.case_decodes, self.case_nones = decodes, nones
            # A recorded decode stands only for a case complete in its recorded plan: a resume re-decodes every
            # arm of an incomplete one, `none` included, so each case's arms come from one runner.
            for case_id, keys in self.plans.items():
                if keys <= decodes.get(case_id, set()):
                    self.decoded.update((case_id, key) for key in keys)
                    if case_id in nones:
                        self.kept[case_id] = nones[case_id]
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a", encoding="utf-8")

    def plan_grew(self, case_id: str, keys: set) -> None:
        """The case's recorded decodes stand when this run's plan asks only for prompts the file decoded.

        A plan that names prompts the file never planned: the case's recorded decodes were made under a smaller
        plan on an earlier dispatch, so drop them — the case re-decodes its whole arm set on this runner. A case
        missing any selected arm re-decodes every selected arm for the same reason.
        """
        recorded = self.plans.setdefault(case_id, set())
        if not keys <= recorded:
            self.decoded = {(case, key) for case, key in self.decoded if case != case_id}
            self.kept.pop(case_id, None)
            recorded |= keys
        if keys <= self.case_decodes.get(case_id, set()):
            self.decoded.update((case_id, key) for key in keys)
            if case_id in self.case_nones:
                self.kept[case_id] = self.case_nones[case_id]
        else:
            self.decoded = {(case, key) for case, key in self.decoded if case != case_id}
            self.kept.pop(case_id, None)

    def write(self, record: dict) -> None:
        self.handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.handle.flush()

    def seed(self, directory: Path, header: dict) -> list[dict]:
        """Take the no-hints decodes in the run files under `directory`, made by another dispatch, as already decoded.

        A decode belongs to its engine and model, so a file of another one is refused. Returns what was read.
        """
        used = []
        for path in sorted(directory.rglob("*.jsonl")):
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            heads = [r for r in records if r["record"] == "run"]
            if not heads or any((h["engine"], h["model"]) != (header["engine"], header["model"]) for h in heads):
                run.fail(f"{path} is not a run file of {header['engine']} on {header['model']}; seed only the same engine and model")
            decodes = [r for r in records if r["record"] == "decode" and r["status"] == "ok" and r["key"] == "none"]
            self.seeded.update({r["case_id"]: r for r in decodes})
            used.append({"file": path.name, "repo_head": heads[0].get("repo_head"), "decodes": len(decodes)})
        return used

    def none_decode(self, case_id: str) -> dict | None:
        """The case's no-hints decode, made in this run or seeded from another dispatch."""
        return self.kept.get(case_id) or self.seeded.get(case_id)


def right_names(case: run.Case, record: dict) -> list[str]:
    """The casefolded names that a no-hints decode spelled exactly: the only names a prior may link."""
    hints = case.truth["hints"]
    right = hints_score.mentions_right(
        hints_score.reference_words(case.truth), hints_score.hypothesis_words(record["segments"]), hints["mentions"])
    return sorted({term.casefold() for term in right})


def _same_segments(a: dict, b: dict) -> bool:
    def pick(record: dict) -> list:
        return [(s.get("start"), s.get("end"), s.get("text"), s.get("language")) for s in record.get("segments", [])]

    return pick(a) == pick(b)


def decode_once(engine, out: RunFile, case: run.Case, key: str, applied: tuple) -> None:
    """One decode per distinct (case, packed prompt): an arm whose prompt packs the same reads the first one.

    A case's `none` decodes in this job: a members-stage decode feeds channel priors but never stands in for it,
    so all of a case's arms come from one runner. When a seeded `none` exists the record reports whether it
    decoded identically. A `none` decode of a name-holding case records `right`, the names it spelled exactly.
    """
    if (case.case_id, key) in out.decoded or (case.case_id, key) in out.done:
        return
    record = engine.decode(case, applied, key)
    record.update(record="decode", key=key, engine=engine.name, runner=runner_identity())
    if key == "none":
        record["wav_sha256"] = run.sha256_file(case.wav)
        if record["status"] == "ok" and case.truth["hints"]["kind"] in ("term", "member"):
            record["right"] = right_names(case, record)
        if record["status"] == "ok" and case.case_id in out.seeded:
            record["seeded_identical"] = _same_segments(record, out.seeded[case.case_id])
    out.write(record)
    if record["status"] == "ok":
        out.done.add((case.case_id, key))
        if key == "none":
            out.kept[case.case_id] = record
    state = record["status"] if record["status"] != "ok" else f"{record['wall_seconds']:.1f}s segments={len(record['segments'])}"
    print(f"{engine.name} {case.case_id:<34} {key:<16} {state}", file=sys.stderr)


def write_arms(engine, out: RunFile, case_id: str, plan: dict) -> None:
    """The case's arm plan, written before its decodes so a run that stops early still says what was planned."""
    out.plan_grew(case_id, {entry["key"] for entry in plan.values()})
    public = {name: {k: v for k, v in entry.items() if not k.startswith("_")} for name, entry in plan.items()}
    out.write({"record": "arms", "case_id": case_id, "engine": engine.name, "arms": public})


def seed_draws(case: run.Case, draws: int) -> list[list[str]] | None:
    """The distractor draws for `--distractor-seeds N`: draw 0 reproduces the build's, draw i re-draws with seed+i.

    The build stores the draw's inputs in the truth's `draw` block, so each re-draw differs from it only by the
    seed; draw 0 is checked against the baked distractors.
    """
    if draws == 1:
        return None
    block = case.truth["hints"].get("draw")
    if block is None:
        run.fail(f"{case.case_id}: --distractor-seeds {draws} needs the build's distractor-draw data; rebuild the cases")
    reference = hints_score.reference_words(case.truth)
    own = [{"term": term} for term in block["excluded"]]
    drawn = [draw_distractors(case.case_id, own, reference, block["pool"], block["seed"] + i, block["count"])
             for i in range(draws)]
    if drawn[0] != case.truth["hints"]["distractors"]:
        run.fail(f"{case.case_id}: the re-drawn seed-0 distractors differ from the build's; rebuild the cases")
    return drawn


def _draw_terms(hints: dict, arm: str, drawn: list[str]) -> tuple:
    """One draw's ranked terms for a distractor-bearing arm: the true terms first for `true+distractors`."""
    from evermatter.speech_hints_catalogue import HintTerm

    noise = tuple(HintTerm(term, "vocabulary_unscoped") for term in drawn)
    if arm == "true+distractors":
        return tuple(HintTerm(entry["term"], "recording") for entry in hints["terms"]) + noise
    return noise


def run_term_layer(engine, out: RunFile, cases: list[run.Case], draws: int = 1, no_hints_only: bool = False,
                   arm_names: frozenset | None = None) -> dict[str, dict]:
    for case in cases:
        if draws > 1 and any(a in _selected(term_arms(case.truth["hints"]), arm_names)
                             for a in ("true+distractors", "distractors")) \
                and case.truth["hints"].get("draw") is None:
            run.fail(f"{case.case_id}: --distractor-seeds {draws} needs the build's distractor-draw data; rebuild the cases")
    plans = {}
    for case in cases:
        arms = _selected(term_arms(case.truth["hints"]), arm_names)
        drawn = None if no_hints_only or not any(a in arms for a in ("true+distractors", "distractors")) \
            else seed_draws(case, draws)
        plan = {}
        for arm, terms in arms.items():
            if arm != "none" and no_hints_only:
                continue
            pool = "scoped" if arm == "vocabulary-scoped" else "terms"
            if drawn is not None and arm in ("true+distractors", "distractors"):
                for i, draw in enumerate(drawn):
                    name = arm if i == 0 else f"{arm}:d{i}"
                    plan[name] = plan_arm(engine, _draw_terms(case.truth["hints"], arm, draw), pool)
                    plan[name]["draw"], plan[name]["draw_terms"] = i, draw
            else:
                plan[arm] = plan_arm(engine, terms, pool)
        plans[case.case_id] = plan
        write_arms(engine, out, case.case_id, plan)
        for entry in plan.values():
            decode_once(engine, out, case, entry["key"], entry["_terms"])
    return plans


def run_language_priors(engine, out: RunFile, cases: list[run.Case], plans: dict[str, dict]) -> None:
    by_language: dict[str, list[run.Case]] = {}
    for case in cases:
        if case.truth["hints"]["kind"] == "language":
            by_language.setdefault(case.truth["hints"]["terms_language"], []).append(case)
    for language, group in sorted(by_language.items()):
        with tempfile.TemporaryDirectory(prefix="hints-lang-") as tmp:
            prior = language_prior(Path(tmp), language, [c.truth["hints"]["terms"] for c in group])
        out.write({"record": "vault", "id": f"lang:{language}", "pages": prior["pages"], "titles": prior["titles"]})
        for case in group:
            plans[case.case_id]["catalogue-lang"] = plan_arm(engine, prior["terms"], f"lang:{language}")
            write_arms(engine, out, case.case_id, plans[case.case_id])
            for planned in plans[case.case_id].values():
                decode_once(engine, out, case, planned["key"], planned["_terms"])


def catalogue_groups(cases: list[run.Case]) -> dict[str, tuple[list[run.Case], list[run.Case]]]:
    """Per development call that has later excerpts: its earlier excerpts (they teach the prior) and its later ones (the tests)."""
    by_call: dict[str, list[run.Case]] = {}
    for case in cases:
        if case.truth["hints"]["kind"] == "term":
            by_call.setdefault(case.truth["hints"]["call"], []).append(case)
    groups = {}
    for call, group in sorted(by_call.items()):
        later = [c for c in group if c.truth["hints"]["half"] == "later"]
        if later:
            groups[call] = ([c for c in group if c.truth["hints"]["half"] == "earlier"], later)
    return groups


def member_right(out: RunFile, names: dict, members: list[str], call: str,
                 wavs: dict[str, Path] | None = None) -> dict[str, set[str]]:
    """Per member of `call`'s channel, the casefolded names that a no-hints decode of its turns spelled right.

    Read from the run files alone. A member whose turns lack a decode has no names to give, and the true names
    never stand in for them, so the channel gets no prior: the refusal names the calls to decode first. A member
    decode of other audio than this build's is refused the same way.
    """
    decodes = {m: [out.none_decode(case_id_of(m, turn)) for turn in names["turns"][m]] for m in members}
    missing = {m: sum(d is None for d in found) for m, found in decodes.items() if None in found}
    if missing:
        listed = ", ".join(f"{m} ({n} of {len(names['turns'][m])} turns)" for m, n in sorted(missing.items()))
        run.fail(f"no prior for the channel of call {call}: no no-hints decode of {listed}. "
                 "Decode them with the members stage and pass its run files to --seed; the prior never falls back to true names")
    for member, found in decodes.items():
        for turn, record in zip(names["turns"][member], found, strict=True):
            wav = (wavs or {}).get(case_id_of(member, turn))
            if wav is not None and record.get("wav_sha256") and record["wav_sha256"] != run.sha256_file(wav):
                run.fail(f"{case_id_of(member, turn)}: the seeded no-hints decode is of other audio than this build's; "
                         "rebuild both from one commit")
    return {m: {name for d in found for name in d["right"]} for m, found in decodes.items()}


def refuse_unfinished_channels(out: RunFile, names: dict, cases: list[run.Case],
                               wavs: dict[str, Path] | None = None) -> None:
    """Before the first decode: a shard whose channels lack member decodes would spend hours on arms it cannot finish."""
    for call in catalogue_groups(cases):
        member_right(out, names, channel_members(names, call)[1:], call, wavs)


def run_catalogue_layer(engine, out: RunFile, cases: list[run.Case], plans: dict[str, dict], names: dict,
                        wavs: dict[str, Path] | None = None) -> None:
    """Task 5.4a: the later excerpts of each development call, with the prior its channel's no-hints decodes could teach."""
    channels = names["channels"]
    for call, (earlier, later) in catalogue_groups(cases).items():
        order = channel_members(names, call)
        right = member_right(out, names, order[1:], call, wavs)
        if not all(out.none_decode(c.case_id) for c in earlier):
            for case in later:
                out.write({"record": "skip", "case_id": case.case_id, "arm": "catalogue",
                           "reason": "the call's earlier excerpts have no no-hints decode in this run; shard by whole calls"})
            continue
        right[call] = {name for c in earlier for name in out.none_decode(c.case_id)["right"]}
        for size in channels["vault_pages"]:
            with tempfile.TemporaryDirectory(prefix="hints-vault-") as tmp:
                prior = prior_for_call(Path(tmp), order, right, names["calls"], channels["sizes"], size)
            vault_id = f"{call}:v{size}"
            out.write({"record": "vault", "id": vault_id, "requested": size, "pages": prior["pages"],
                       "members": prior["members"], "titles": prior["titles"]})
            for case in later:
                for channel, terms in prior["terms"].items():
                    plans[case.case_id][f"catalogue-c{channel}-v{size}"] = plan_arm(engine, terms, vault_id)
        for case in later:
            plans[case.case_id]["oracle"] = dict(plans[case.case_id]["true"])
            write_arms(engine, out, case.case_id, plans[case.case_id])
            for entry in list(plans[case.case_id].values()):
                decode_once(engine, out, case, entry["key"], entry["_terms"])


def cmd_run(args: argparse.Namespace) -> None:
    all_cases, manifest_sha, names = load_dir(Path(args.cases))
    cases = select_cases(all_cases, args.only)
    arm_names = select_arm_names(args.arms)
    if args.members:
        cases = [c for c in cases if c.truth["hints"]["kind"] in ("term", "member")]
    out = RunFile(Path(args.out), args.resume)
    engine = make_engine(args.engine, args.threads, args.model, args.device)
    code = run.code_identity()
    if code["standin_copy"]:
        run.fail("the hints evaluation measures the commit under test; run it from that checkout, not a stand-in copy")
    header = {"record": "run", "kind": "hints", "engine": engine.name, **engine.session.describe(),
              "cases_dir": args.cases, "manifest_sha256": manifest_sha, "repo_head": code["harness"], "code": code,
              "runner": runner_identity(), "distractor_seeds": args.distractor_seeds,
              "only": args.only, "arms": args.arms, "members_stage": args.members,
              "started_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    header["seeds"] = [seed for directory in args.seed or [] for seed in out.seed(Path(directory), header)]
    out.write(header)
    wavs = {c.case_id: c.wav for c in all_cases}
    if not (args.members or args.no_auto or arm_names is not None):
        refuse_unfinished_channels(out, names, cases, wavs)
    plans = run_term_layer(engine, out, cases, draws=args.distractor_seeds, no_hints_only=args.members,
                           arm_names=arm_names)
    # The automatic layers (language priors and the channels' catalogue) add arms nothing in `--arms` names.
    if not args.members and arm_names is None:
        run_language_priors(engine, out, cases, plans)
        if not args.no_auto:
            run_catalogue_layer(engine, out, cases, plans, names, wavs)
    print(f"wrote {args.out}")


def cmd_pack(args: argparse.Namespace) -> None:
    """How many true terms survive packing, per case and arm, from the order and the tokenizer alone."""
    cases, _sha, _names = load_dir(Path(args.cases))
    engine = make_engine(args.engine, args.threads, args.model)
    report = {}
    for case in select_cases(cases, args.only):
        hints = case.truth["hints"]
        report[case.case_id] = {
            arm: {"true_terms": len(hints["terms"]), **{k: v for k, v in plan_arm(engine, terms, "terms").items() if k in ("dropped", "total", "applied")}}
            for arm, terms in term_arms(hints).items()
        }
    run.dump_json(Path(args.out), {"engine": engine.name, "cases": report})
    print(f"wrote {args.out}")


# ------------------------------------------------------------------------------------------- score


def table(summary: dict) -> str:
    """One line per engine, kind and arm: counts and rates as the summary holds them, nothing computed here."""
    def rate(entry: dict) -> str:
        return "n/a" if entry.get("p") is None else f"{entry['p']:.3f} [{entry['lo']:.3f}, {entry['hi']:.3f}]"

    def delta(paired: dict) -> str:
        interval = paired.get("clustered") or paired
        mean, lo, hi = interval.get("mean"), interval.get("lo"), interval.get("hi")
        if mean is None:
            return "n/a"
        return f"{mean:.3f} [{lo:.3f}, {hi:.3f}]" if lo is not None else f"{mean:.3f}"

    lines = [f"{'engine':<15}{'kind':<10}{'arm':<24}{'cases':>6}  {'term error':<24}{'Δ term':<26}{'other error':<24}{'insertions':>11}{'at limit':>9}{'main moved':<12}"]
    for engine, kinds in sorted(summary.items()):
        for kind, arms in sorted(kinds.items()):
            for arm, entry in arms.items():
                limit = sum(v["reached"] for v in entry["generation_limit"].values())
                main = entry["main_windows"]
                lines.append(
                    f"{engine:<15}{kind:<10}{arm:<24}{entry['cases']:>6}  {rate(entry['term_error']):<24}{delta(entry['term_error_vs_none']):<26}"
                    f"{rate(entry['other_error']):<24}{entry['insertions']['total']:>11}{limit:>9}  "
                    f"{main['changed']}/{main['compared']} (+{main['unmatched']})"
                )
    return "\n".join(lines)


def cmd_score(args: argparse.Namespace) -> None:
    runs = hints_score.load_runs([Path(p) for p in args.runs])
    # Arm plans and decodes are keyed by case and prompt only, so two engines in one load would overwrite each other.
    if len({header["engine"] for header in runs["headers"]}) > 1:
        run.fail("score one engine at a time (shards of one engine may share a call); `pool` joins the score files")
    cases, manifest_sha, _names = load_dir(Path(args.cases))
    for header in runs["headers"]:
        if header["manifest_sha256"] != manifest_sha:
            run.fail(f"a run file was made from other cases than {args.cases}")
    rows = hints_score.case_rows(cases, runs)
    summary = hints_score.summarise(rows)
    run.dump_json(Path(args.out), {
        "cases_dir": args.cases, "manifest_sha256": manifest_sha,
        "runs": [{k: h[k] for k in ("engine", "repo_head", "threads", "started_utc")} for h in runs["headers"]],
        "states": hints_score.states(rows), "summary": summary, "rows": rows,
    })
    print(table(summary))
    print(f"scored {len(rows)} rows: {hints_score.states(rows)}; wrote {args.out}")


def cmd_terms(args: argparse.Namespace) -> None:
    """The language-term rule's pick for a text: a dry check of scripts without spaces, no decode needed."""
    recipes = load_recipes(Path(args.recipes))
    rule = dict(recipes["language_cases"]["terms"])
    if args.min_characters is not None:
        rule["min_characters"] = args.min_characters
    if args.max_terms is not None:
        rule["max_terms"] = args.max_terms
    truth = {"regions": [{"kind": "speech", "language": args.language,
                          "reference_text": Path(args.text_file).read_text(encoding="utf-8")}]}
    terms = language_terms(truth, args.language, rule)
    for entry in terms:
        print(entry["term"])
    print(f"{len(terms)} terms ({args.language})", file=sys.stderr)


def cmd_pool(args: argparse.Namespace) -> None:
    """One summary over the score files of several shards (a dispatch decodes one shard of the cases)."""
    rows, owner = [], {}
    for path in args.scores:
        shard = json.loads(Path(path).read_text(encoding="utf-8"))
        for row in shard["rows"]:
            if owner.setdefault((row["case_id"], row["engine"]), path) != path:
                run.fail(f"{row['case_id']} is in {owner[(row['case_id'], row['engine'])]} and {path}; its draw would count twice")
            rows.append(row)
    summary = hints_score.summarise(rows)
    run.dump_json(Path(args.out), {"pooled": list(args.scores), "states": hints_score.states(rows), "summary": summary, "rows": rows})
    print(table(summary))
    print(f"pooled {len(rows)} rows from {len(args.scores)} score files: {hints_score.states(rows)}; wrote {args.out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="cases from hints-dev.json")
    build.add_argument("--recipes", default=str(HERE / "hints-dev.json"))
    build.add_argument("--set", dest="set", choices=("dev", "heldout"), default="dev",
                       help="which recipe split to build; heldout needs --heldout-protocol")
    build.add_argument("--heldout-protocol", metavar="PATH",
                       help="the frozen held-out protocol file; --set heldout requires it and it must exist")
    build.add_argument("--out", required=True)
    build.add_argument("--cache", default=str(hints_corpus.DEFAULT_CACHE))
    build.add_argument("--fleurs-root", default=str(run.DEFAULT_ROOT))
    build.add_argument("--only", nargs="+", metavar="CASE_CALL_OR_KIND")
    build.set_defaults(func=cmd_build)
    for name, func, helptext in (("pack", cmd_pack, "true terms that survive packing, no decode"), ("run", cmd_run, "decode every arm of every case")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--cases", required=True)
        sp.add_argument("--engine", required=True, choices=sorted(ENGINES))
        sp.add_argument("--model", default="large-v3", help="faster-whisper model name (the ONNX engine uses its pinned artifact)")
        sp.add_argument("--threads", type=int)
        sp.add_argument("--only", nargs="+", metavar="CASE_CALL_OR_KIND",
                        help="case ids, call ids, or kind:<kind> (term, member, language, noise)")
        sp.add_argument("--out", required=True)
        sp.set_defaults(func=func)
        if name == "run":
            sp.add_argument("--resume", action="store_true")
            sp.add_argument("--no-auto", action="store_true", help="skip the automatic layer (task 5.4a)")
            sp.add_argument("--arms", nargs="+", choices=TERM_ARMS, metavar="ARM",
                            help="decode only these term-layer arms (`none` always decodes); the automatic layers run only when unset")
            sp.add_argument("--members", action="store_true",
                            help="members stage: decode only the no-hints arm of the selected cases, for other dispatches' priors")
            sp.add_argument("--seed", nargs="+", metavar="DIR",
                            help="folders of members-stage run files (same engine and model); they feed channel priors, never a case's none")
            sp.add_argument("--device", choices=("cpu", "cuda"), default="cpu",
                            help="faster-whisper device (the design's GPU confirmation run passes cuda)")
            sp.add_argument("--distractor-seeds", type=int, default=1, metavar="N",
                            help="decode each distractor-bearing arm once per fixed draw, N draws")
    score = sub.add_parser("score", help="per-case rows and per-arm summaries")
    score.add_argument("--cases", required=True)
    score.add_argument("--runs", nargs="+", required=True)
    score.add_argument("--out", required=True)
    score.set_defaults(func=cmd_score)
    pool = sub.add_parser("pool", help="one summary over the score files of several shards")
    pool.add_argument("--scores", nargs="+", required=True)
    pool.add_argument("--out", required=True)
    pool.set_defaults(func=cmd_pool)
    terms = sub.add_parser("terms", help="print the terms the language-term rule picks for a text")
    terms.add_argument("--language", required=True, metavar="CODE")
    terms.add_argument("--text-file", required=True, metavar="FILE")
    terms.add_argument("--recipes", default=str(HERE / "hints-dev.json"))
    terms.add_argument("--min-characters", type=int)
    terms.add_argument("--max-terms", type=int)
    terms.set_defaults(func=cmd_terms)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
