"""Speech vocabulary hints evaluation (design decision 7): build cases, run an engine over their arms, score.

    build  hints-dev.json -> Earnings-21 speaker turns and FLEURS cases -> WAVs + truth JSON + manifest
    pack   how many true terms survive packing, per engine: needs the tokenizer, never decodes
    run    one engine over the cases and arms -> one JSONL (the product's own decode, hints passed to it)
    score  case directory + run files -> per-case rows and per-arm summaries (decides nothing)
    pool   the score files of several shards -> one summary

The held-out list is refused here: the held-out protocol builds it once, after the development gates are fixed.
See README.md ("Hints dimension") for the method, licences and the dispatch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # `python -I` drops the script's own folder
import hints_corpus  # noqa: E402
import hints_score  # noqa: E402
import hints_vault  # noqa: E402
import product_arm  # noqa: E402
import run  # noqa: E402

NAMES_FILE = "names.json"  # next to the cases: every call's names, for distractors and the vaults
TERM_ARMS = ("none", "true", "true+distractors", "distractors")  # design decision 7, in the product's order


def load_recipes(path: Path) -> dict:
    recipes = json.loads(path.read_text(encoding="utf-8"))
    if recipes.get("split") == "heldout":
        run.fail(f"{path.name} is the held-out list: build it only through the held-out protocol")
    if recipes.get("split") != "dev":
        run.fail(f"{path.name}: 'split' must be 'dev'")
    for key in ("corpus", "labels", "selection", "distractors", "calls", "pool_calls", "language_cases", "channels"):
        if key not in recipes:
            run.fail(f"{path.name}: missing '{key}'")
    return recipes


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


def hints_block(kind: str, terms_language: str | None, terms: list[dict], mentions: list[dict], distractors: list[str],
                call: str | None = None, turn: int | None = None, half: str | None = None) -> dict:
    return {"kind": kind, "terms_language": terms_language, "call": call, "turn": turn, "half": half,
            "terms": terms, "mentions": mentions, "distractors": distractors}


def term_truth(excerpt: hints_corpus.Excerpt, case_id: str, half: str, distractors: list[str], seed: int) -> dict:
    seconds = round(excerpt.seconds, 3)
    return {
        "case_id": case_id, "category": "terms", "seed": seed, "gap_seconds": 0.0, "sample_rate": run.SAMPLE_RATE,
        "clipped_samples": 0, "duration_seconds": seconds,
        "regions": [{"kind": "speech", "language": "en", "config": "earnings21", "split": excerpt.call,
                     "utterance_id": f"{excerpt.call}:{excerpt.turn}", "reference_text": excerpt.reference_text,
                     "start": 0.0, "end": seconds, "scored_wer": True}],
        "hints": hints_block("term", "en", list(excerpt.terms), list(excerpt.mentions), distractors,
                             excerpt.call, excerpt.turn, half),
    }


def cmd_build(args: argparse.Namespace) -> None:
    recipes_path = Path(args.recipes).resolve()
    recipes = load_recipes(recipes_path)
    out, cache = Path(args.out), Path(args.cache)
    corpus, labels = recipes["corpus"], hints_corpus.load_labels(recipes, recipes_path.parent)
    sources: dict[str, str] = {}
    names: dict[str, list[dict]] = {}
    excerpts: dict[str, dict[int, hints_corpus.Excerpt]] = {}
    for call in [*recipes["calls"], *recipes["pool_calls"]]:
        words, turns, categories = hints_corpus.load_call(corpus, call, cache, labels)
        names[call] = hints_corpus.call_names(words, categories)
        for key in ("nlp", "rttm", "tags"):
            rel = hints_corpus.call_files(call)[key]
            sources[rel] = run.sha256_file(hints_corpus.fetch(corpus, rel, cache))
        if call in recipes["calls"]:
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
    wanted = [c["case"] for c in lc["cases"]] + list(lc["noise_cases"])
    wanted = [case for case in wanted if not only or case in only]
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
    languages = {c["case"]: c["terms_language"] for c in lc["cases"]}
    for case, truth in fleurs_truths.items():
        reference = hints_score.reference_words(truth)
        if case in languages:
            language = languages[case]
            terms = language_terms(truth, language, lc["terms"])
            others = [word for other, t in fleurs_truths.items() if other != case for word in _language_words(t, language, lc["terms"])]
            distractors = draw_distractors(case, terms, reference, others, seed, recipes["distractors"]["per_case"])
            truth["hints"] = hints_block("language", language, terms, mentions_of(reference, terms), distractors)
        else:
            distractors = draw_distractors(case, [], reference, pool_names, seed, recipes["distractors"]["per_case"])
            truth["hints"] = hints_block("noise", None, [], [], distractors)
        _write_case(out, case, truth, manifest_cases)

    for call, turns in sorted(recipes["calls"].items()):
        chosen = [t for t in turns if not only or call in only or f"hints-{call}-t{t:03d}" in only]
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
            excerpt, case = excerpts[call][turn], f"hints-{call}-t{turn:03d}"
            half = "earlier" if turns.index(turn) < (len(turns) + 1) // 2 else "later"
            reference = run.normalise(excerpt.reference_text).split()
            others = [entry["term"] for other, items in names.items() if other != call for entry in items]
            distractors = draw_distractors(case, own, reference, others, seed, recipes["distractors"]["per_case"])
            truth = term_truth(excerpt, case, half, distractors, seed)
            truth["duration_seconds"] = round(len(wave) / run.SAMPLE_RATE, 3)
            run.write_wav(out / f"{case}.wav", wave)
            _write_case(out, case, truth, manifest_cases)

    run.dump_json(out / NAMES_FILE, {
        "calls": names, "dev_calls": sorted(recipes["calls"]), "pool_calls": sorted(recipes["pool_calls"]),
        "channels": recipes["channels"],
    })
    run.dump_json(out / "manifest.json", {
        "recipes": recipes["name"],
        "recipes_sha256": run.sha256_file(recipes_path),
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
    """`only` names case ids or call ids; a call id selects every excerpt of that call."""
    if not only:
        return cases
    wanted = set(only)
    chosen = [c for c in cases if c.case_id in wanted or c.truth["hints"]["call"] in wanted]
    if missing := wanted - {c.case_id for c in chosen} - {c.truth["hints"]["call"] for c in chosen}:
        run.fail(f"no case or call is named {sorted(missing)}")
    return chosen


def term_arms(hints: dict) -> dict[str, tuple]:
    """The case's arms as ranked terms. A case with no true terms (noise) has only the no-hints and distractor arms."""
    from exomem.speech_hints_catalogue import HintTerm  # the product's own term type

    true = tuple(HintTerm(entry["term"], "recording") for entry in hints["terms"])
    noise = tuple(HintTerm(term, "vocabulary") for term in hints["distractors"])
    arms = {"none": (), "true": true, "true+distractors": true + noise, "distractors": noise}
    return {name: arms[name] for name in TERM_ARMS if arms[name] or name == "none"} if true else {n: arms[n] for n in ("none", "distractors")}


def plan_arm(engine, terms: tuple, pool: str) -> dict:
    """What an arm sends: the packed terms the engine fits, their sha as the decode key, and what was cut.

    Arms whose packed text is identical share one decode, so the key is the text, not the arm.
    """
    from exomem import speech_hints

    packed = engine.pack(terms)
    key = hashlib.sha256(packed.text.encode()).hexdigest()[:16] if packed.applied else "none"
    return {"key": key, "applied": speech_hints.applied_as_data(packed), "dropped": len(packed.dropped),
            "total": len(terms), "pool": pool, "_terms": packed.applied}


# ---------------------------------------------------------------------------- the automatic layer


def channel_order(call: str, others: list[str], seed: int) -> list[str]:
    """The test call, then the other calls in a seeded order: channel n is the first n of them (nested)."""
    shuffled = sorted(others)
    random.Random(f"{seed}:{call}").shuffle(shuffled)
    return [call, *shuffled]


def prior_for_call(tmp: Path, call: str, right: set[str], names: dict[str, list[dict]], order: list[str],
                   sizes: list[int], pages: int) -> dict:
    """The product's catalogue prior for one test call, from a synthetic vault of up to `pages` Entity pages.

    Notes of the other calls link their true names. The test call's note links only `right`, the casefolded
    names that a no-hints decode of its earlier excerpts spelled exactly, as a compiling agent would: names
    it never saw have no page of their own. A name beyond the `pages` first by channel order has no page.
    Returns the resolved terms per channel size, the catalogue's titles, and the pages written.
    """
    from exomem import speech_hints_catalogue as catalogue

    linked = {member: names[member] for member in order}
    linked[call] = [e for e in names[call] if e["term"].casefold() in right]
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
        doc = catalogue.build(vault)
        key = catalogue.disclosure_key(vault, f"Knowledge Base/Sources/call-{call}.md")
        resolved = {
            size: catalogue.resolve(doc, {"type": "source", "tags": [f"ch{size}"]}, key).terms for size in sizes
        }
        titles = sorted(e["title"] for e in doc["entities"])
    return {"terms": resolved, "titles": titles, "pages": len(pages_written)}


def language_prior(tmp: Path, language: str, groups: list[list[dict]]) -> dict:
    """A channel prior in one language: one note per bilingual case, each linking that case's terms in `language`."""
    from exomem import speech_hints_catalogue as catalogue

    unique = list({e["term"].casefold(): e for group in groups for e in group}.values())
    with hints_vault.isolated_vault(tmp) as vault:
        targets = hints_vault.write_entities(vault, unique)
        source = hints_vault.write_source(vault, f"words-{language}", ["lang"])
        for index, group in enumerate(groups):
            hints_vault.write_note(vault, f"note-{index}", source, [targets[e["term"]] for e in group], index)
        hints_vault.rebuild_graph(vault)
        doc = catalogue.build(vault)
        key = catalogue.disclosure_key(vault, f"Knowledge Base/Sources/words-{language}.md")
        terms = catalogue.resolve(doc, {"type": "source", "tags": ["lang"]}, key).terms
        titles = sorted(e["title"] for e in doc["entities"])
    return {"terms": terms, "titles": titles, "pages": len(unique)}


# ----------------------------------------------------------------------------------------- engines


class FasterWhisperEngine:
    """The product's faster-whisper CPU configuration."""

    name = "faster-whisper"

    def __init__(self, threads: int | None, model: str):
        os.environ["EXOMEM_ASR_BACKEND"] = "faster-whisper"
        self.session = run.Session("cpu", model, None, False, None, False, None, threads)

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
        os.environ["EXOMEM_ASR_BACKEND"] = "onnx"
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


def make_engine(name: str, threads: int | None, model: str):
    if threads is not None:
        os.environ["EXOMEM_CPU_THREADS"] = str(threads)  # read when the engine loads, the product's own mechanism
    return ENGINES[name](threads, model)


# --------------------------------------------------------------------------------------------- run


class RunFile:
    """The JSONL being written, and the decodes already in it (a resumed run skips them)."""

    def __init__(self, path: Path, resume: bool):
        self.path, self.decoded, self.kept = path, set(), {}
        if path.exists():
            if not resume:
                run.fail(f"{path} exists; pass --resume to continue it or choose another file")
            for line in path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                if record["record"] == "decode" and record["status"] == "ok":
                    self.decoded.add((record["case_id"], record["key"]))
                    if record["key"] == "none":
                        self.kept[record["case_id"]] = record
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a", encoding="utf-8")

    def write(self, record: dict) -> None:
        self.handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.handle.flush()


def decode_once(engine, out: RunFile, case: run.Case, key: str, applied: tuple) -> None:
    """One decode per distinct (case, packed prompt): an arm whose prompt packs the same reads the first one."""
    if (case.case_id, key) in out.decoded:
        return
    record = engine.decode(case, applied, key)
    record.update(record="decode", key=key, engine=engine.name)
    out.write(record)
    if record["status"] == "ok":
        out.decoded.add((case.case_id, key))
        if key == "none":
            out.kept[case.case_id] = record
    state = record["status"] if record["status"] != "ok" else f"{record['wall_seconds']:.1f}s segments={len(record['segments'])}"
    print(f"{engine.name} {case.case_id:<34} {key:<16} {state}", file=sys.stderr)


def write_arms(engine, out: RunFile, case_id: str, plan: dict) -> None:
    """The case's arm plan, written before its decodes so a run that stops early still says what was planned."""
    public = {name: {k: v for k, v in entry.items() if not k.startswith("_")} for name, entry in plan.items()}
    out.write({"record": "arms", "case_id": case_id, "engine": engine.name, "arms": public})


def run_term_layer(engine, out: RunFile, cases: list[run.Case]) -> dict[str, dict]:
    plans = {}
    for case in cases:
        plans[case.case_id] = {arm: plan_arm(engine, terms, "terms") for arm, terms in term_arms(case.truth["hints"]).items()}
        write_arms(engine, out, case.case_id, plans[case.case_id])
        for entry in plans[case.case_id].values():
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
            entry = plans[case.case_id]["catalogue-lang"] = plan_arm(engine, prior["terms"], f"lang:{language}")
            write_arms(engine, out, case.case_id, plans[case.case_id])
            decode_once(engine, out, case, entry["key"], entry["_terms"])


def run_catalogue_layer(engine, out: RunFile, cases: list[run.Case], plans: dict[str, dict], names: dict) -> None:
    """Task 5.4a: the later excerpts of each development call, with the prior its earlier excerpts could teach."""
    channels = names["channels"]
    by_call: dict[str, list[run.Case]] = {}
    for case in cases:
        if case.truth["hints"]["kind"] == "term":
            by_call.setdefault(case.truth["hints"]["call"], []).append(case)
    for call, group in sorted(by_call.items()):
        earlier = [c for c in group if c.truth["hints"]["half"] == "earlier"]
        later = [c for c in group if c.truth["hints"]["half"] == "later"]
        if not later:
            continue
        if not all(c.case_id in out.kept for c in earlier):
            for case in later:
                out.write({"record": "skip", "case_id": case.case_id, "arm": "catalogue",
                           "reason": "the call's earlier excerpts have no no-hints decode in this run; shard by whole calls"})
            continue
        right: set[str] = set()
        for case in earlier:
            hints, record = case.truth["hints"], out.kept[case.case_id]
            right |= {t.casefold() for t in hints_score.mentions_right(
                hints_score.reference_words(case.truth), hints_score.hypothesis_words(record["segments"]), hints["mentions"])}
        others = [c for c in [*names["dev_calls"], *names["pool_calls"]] if c != call]
        order = channel_order(call, others, channels["seed"])
        for size in channels["vault_pages"]:
            with tempfile.TemporaryDirectory(prefix="hints-vault-") as tmp:
                prior = prior_for_call(Path(tmp), call, right, names["calls"], order, channels["sizes"], size)
            vault_id = f"{call}:v{size}"
            out.write({"record": "vault", "id": vault_id, "requested": size, "pages": prior["pages"], "titles": prior["titles"]})
            for case in later:
                for channel, terms in prior["terms"].items():
                    plans[case.case_id][f"catalogue-c{channel}-v{size}"] = plan_arm(engine, terms, vault_id)
        for case in later:
            plans[case.case_id]["oracle"] = dict(plans[case.case_id]["true"])
            write_arms(engine, out, case.case_id, plans[case.case_id])
            for entry in list(plans[case.case_id].values()):
                decode_once(engine, out, case, entry["key"], entry["_terms"])


def cmd_run(args: argparse.Namespace) -> None:
    cases, manifest_sha, names = load_dir(Path(args.cases))
    cases = select_cases(cases, args.only)
    out = RunFile(Path(args.out), args.resume)
    engine = make_engine(args.engine, args.threads, args.model)
    code = run.code_identity()
    if code["standin_copy"]:
        run.fail("the hints evaluation measures the commit under test; run it from that checkout, not a stand-in copy")
    out.write({"record": "run", "kind": "hints", "engine": engine.name, **engine.session.describe(),
               "cases_dir": args.cases, "manifest_sha256": manifest_sha, "repo_head": code["harness"], "code": code,
               "only": args.only, "started_utc": datetime.now(UTC).isoformat(timespec="seconds")})
    plans = run_term_layer(engine, out, cases)
    run_language_priors(engine, out, cases, plans)
    if not args.no_auto:
        run_catalogue_layer(engine, out, cases, plans, names)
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

    lines = [f"{'engine':<15}{'kind':<10}{'arm':<24}{'cases':>6}  {'term error':<24}{'other error':<24}{'insertions':>11}{'at limit':>9}{'main moved':>11}"]
    for engine, kinds in sorted(summary.items()):
        for kind, arms in sorted(kinds.items()):
            for arm, entry in arms.items():
                limit = sum(v["reached"] for v in entry["generation_limit"].values())
                main = entry["main_windows"]
                lines.append(
                    f"{engine:<15}{kind:<10}{arm:<24}{entry['cases']:>6}  {rate(entry['term_error']):<24}{rate(entry['other_error']):<24}"
                    f"{entry['insertions']['total']:>11}{limit:>9}  {main['changed']}/{main['compared']} (+{main['unmatched']})"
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
    build.add_argument("--out", required=True)
    build.add_argument("--cache", default=str(hints_corpus.DEFAULT_CACHE))
    build.add_argument("--fleurs-root", default=str(run.DEFAULT_ROOT))
    build.add_argument("--only", nargs="+", metavar="CASE_OR_CALL")
    build.set_defaults(func=cmd_build)
    for name, func, helptext in (("pack", cmd_pack, "true terms that survive packing, no decode"), ("run", cmd_run, "decode every arm of every case")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--cases", required=True)
        sp.add_argument("--engine", required=True, choices=sorted(ENGINES))
        sp.add_argument("--model", default="large-v3", help="faster-whisper model name (the ONNX engine uses its pinned artifact)")
        sp.add_argument("--threads", type=int)
        sp.add_argument("--only", nargs="+", metavar="CASE_OR_CALL")
        sp.add_argument("--out", required=True)
        sp.set_defaults(func=func)
        if name == "run":
            sp.add_argument("--resume", action="store_true")
            sp.add_argument("--no-auto", action="store_true", help="skip the automatic layer (task 5.4a)")
    score = sub.add_parser("score", help="per-case rows and per-arm summaries")
    score.add_argument("--cases", required=True)
    score.add_argument("--runs", nargs="+", required=True)
    score.add_argument("--out", required=True)
    score.set_defaults(func=cmd_score)
    pool = sub.add_parser("pool", help="one summary over the score files of several shards")
    pool.add_argument("--scores", nargs="+", required=True)
    pool.add_argument("--out", required=True)
    pool.set_defaults(func=cmd_pool)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
