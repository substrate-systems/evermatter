"""Earnings-21 excerpts for the speech vocabulary hints evaluation: fetch, turn mapping, selection, cutting.

Every key here comes from the corpus's own files, never from a model. A call's reference (`.nlp`) has no
token timestamps, so an excerpt is one whole speaker turn: the call's RTTM gives each turn's time span, and
the `.nlp` file's speaker runs give each turn's words, matched in order. A call is usable only when the two
sequences agree. A name is a span the corpus tags with a label that `hints-labels.json` lists.

`python -I hints_corpus.py plan` writes the development and held-out call lists; `hints.py build` cuts the audio.
"""

from __future__ import annotations

import argparse
import ast
import csv
import dataclasses
import io
import json
import random
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `python -I` drops the script's own folder from sys.path, and `run` sits beside this file.
sys.path.insert(0, str(HERE))
import run  # noqa: E402

DEFAULT_CACHE = Path("/tmp/speech-languages/earnings21")  # public data only, outside the repository
FETCH_ATTEMPTS = 3
FETCH_TIMEOUT_SECONDS = 120
HELDOUT_FILE = "hints-heldout.json"
HELDOUT_NOTE = (
    "Held-out set of the speech vocabulary hints evaluation: calls and turn numbers only. "
    "The tools here refuse it; the held-out protocol builds it once, after the development gates are fixed."
)


@dataclasses.dataclass(frozen=True)
class Word:
    text: str
    speaker: str
    ids: tuple[str, ...]  # every entity id the corpus puts on this token; nested spans list several


@dataclasses.dataclass(frozen=True)
class Turn:
    start: float
    end: float
    speaker: str

    @property
    def seconds(self) -> float:
        return self.end - self.start


@dataclasses.dataclass(frozen=True)
class Excerpt:
    """One whole speaker turn with the names the corpus tags in it."""

    call: str
    turn: int  # index among the call's merged RTTM turns
    start: float
    end: float
    reference_text: str
    terms: tuple[dict, ...]  # distinct names in order of first mention: {"term", "category"}
    mentions: tuple[dict, ...]  # {"term", "first", "stop"}: word positions in the normalised reference

    @property
    def seconds(self) -> float:
        return self.end - self.start


# ------------------------------------------------------------------------------------------ fetch


def fetch(corpus: dict, rel_path: str, cache: Path) -> Path:
    """One file of the pinned corpus revision into the cache; a finished download is never repeated."""
    target = cache / corpus["revision"] / rel_path
    if target.exists():
        return target
    url = f"https://raw.githubusercontent.com/{corpus['repo']}/{corpus['revision']}/{rel_path}"
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - https, fixed host
                data = response.read()
            partial = target.with_name(target.name + ".part")
            partial.write_bytes(data)
            partial.replace(target)
            return target
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if attempt == FETCH_ATTEMPTS:
                run.fail(f"cannot download {rel_path}: {error}")
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def call_files(call: str) -> dict[str, str]:
    dataset = "earnings21"
    return {
        "nlp": f"{dataset}/transcripts/nlp_references/{call}.nlp",
        "rttm": f"{dataset}/rttms/{call}.rttm",
        "tags": f"{dataset}/transcripts/wer_tags/{call}.wer_tag.json",
        "audio": f"{dataset}/media/{call}.mp3",
    }


# ----------------------------------------------------------------------------------------- parsing


def parse_nlp(text: str) -> list[Word]:
    """The `.nlp` rows: pipe separated, no quoting, entity ids as a Python list literal in `wer_tags`."""
    rows = csv.reader(io.StringIO(text), delimiter="|", quoting=csv.QUOTE_NONE)
    header = next(rows)
    token, speaker, tags = header.index("token"), header.index("speaker"), header.index("wer_tags")
    return [Word(row[token], row[speaker], tuple(str(i) for i in ast.literal_eval(row[tags]))) for row in rows if row]


def parse_rttm(text: str) -> list[Turn]:
    """Speaker turns: consecutive segments of one speaker merge into one turn."""
    turns: list[Turn] = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 8 or fields[0] != "SPEAKER":
            continue
        start, seconds, speaker = float(fields[3]), float(fields[4]), fields[7]
        if turns and turns[-1].speaker == speaker:
            turns[-1] = Turn(turns[-1].start, start + seconds, speaker)
        else:
            turns.append(Turn(start, start + seconds, speaker))
    return turns


def speaker_runs(words: list[Word]) -> list[tuple[str, int, int]]:
    """Consecutive tokens of one speaker: (speaker, first token, one past the last)."""
    runs: list[tuple[str, int, int]] = []
    for index, word in enumerate(words):
        if runs and runs[-1][0] == word.speaker:
            runs[-1] = (word.speaker, runs[-1][1], index + 1)
        else:
            runs.append((word.speaker, index, index + 1))
    return runs


def map_turns(turns: list[Turn], runs: list[tuple[str, int, int]]) -> list[tuple[Turn, int, int]] | None:
    """Each turn with its token range, or None when the call cannot be mapped.

    The two files describe one conversation, so they must agree on how many turns there are and who speaks
    each one. The speaker order check is stricter than the count the owner named: a call whose counts agree by
    chance but whose speakers do not would key the wrong words to a turn's audio.
    """
    if len(turns) != len(runs) or [t.speaker for t in turns] != [r[0] for r in runs]:
        return None
    return [(turn, first, stop) for turn, (_speaker, first, stop) in zip(turns, runs, strict=True)]


def name_categories(sidecar: dict, labels: dict[str, str]) -> dict[str, str]:
    """Entity id -> name category, for the ids whose corpus label `labels` lists. Other labels are not names."""
    return {
        entity: labels[info["entity_type"]]
        for entity, info in sidecar.items()
        if info.get("entity_type") in labels
    }


def name_spans(words: list[Word], categories: dict[str, str]) -> list[dict]:
    """The call's names in order of appearance: {"term", "category", "first", "stop"} over token positions.

    An id the sidecar lacks is skipped: the corpus tags a token with an id it never describes, now and then.
    A span that is not one run of tokens is skipped too, since its key would not be one stretch of audio.
    """
    positions: dict[str, list[int]] = {}
    for index, word in enumerate(words):
        for entity in word.ids:
            if entity in categories:
                positions.setdefault(entity, []).append(index)
    spans = []
    for entity, where in positions.items():
        if where[-1] - where[0] + 1 != len(where):
            continue
        term = unicodedata.normalize("NFC", " ".join(words[i].text for i in where))
        if speech_hints().term_error(term) is not None:
            continue
        spans.append({"term": term, "category": categories[entity], "first": where[0], "stop": where[-1] + 1})
    return sorted(spans, key=lambda span: span["first"])


def speech_hints():
    """The product's hint rules, read from this checkout's source, not an installed copy."""
    sys.path.insert(0, str(run.REPO / "src"))
    from evermatter import speech_hints as module

    return module


def call_names(words: list[Word], categories: dict[str, str]) -> list[dict]:
    """The distinct names of a whole call, case-folded to one entry, in order of first mention."""
    seen: dict[str, dict] = {}
    for span in name_spans(words, categories):
        seen.setdefault(span["term"].casefold(), {"term": span["term"], "category": span["category"]})
    return list(seen.values())


def normalised_words(token: str) -> list[str]:
    return run.normalise(token).split()


def excerpts_of_call(call: str, words: list[Word], turns: list[Turn], categories: dict[str, str], selection: dict) -> list[Excerpt] | None:
    """The call's eligible excerpts in turn order; None when the turn mapping fails.

    Eligible: a whole turn of `min_seconds` to `max_seconds` that holds a name, whose word rate is plausible.
    The word-rate bound is a numeric guard that the turn's audio and its words are the same stretch: it never
    reads what a word means.
    """
    mapped = map_turns(turns, speaker_runs(words))
    if mapped is None:
        return None
    spans = name_spans(words, categories)
    excerpts = []
    for number, (turn, first, stop) in enumerate(mapped):
        if not selection["min_seconds"] <= turn.seconds <= selection["max_seconds"]:
            continue
        rate = (stop - first) / turn.seconds
        if not selection["min_words_per_second"] <= rate <= selection["max_words_per_second"]:
            continue
        # A span that crosses the turn's edge is not a whole mention in this audio; it stays an ordinary word.
        inside = [span for span in spans if first <= span["first"] and span["stop"] <= stop]
        if not inside:
            continue
        spoken = [normalised_words(word.text) for word in words[first:stop]]
        offsets = [0]
        for tokens in spoken:
            offsets.append(offsets[-1] + len(tokens))
        terms: dict[str, dict] = {}
        mentions = []
        for span in inside:
            key = span["term"].casefold()
            terms.setdefault(key, {"term": span["term"], "category": span["category"]})
            mentions.append({"term": terms[key]["term"], "first": offsets[span["first"] - first], "stop": offsets[span["stop"] - first]})
        reference_text = " ".join(word.text for word in words[first:stop])
        if offsets[-1] != len(run.normalise(reference_text).split()):
            continue  # the mention positions would not line up with the scorer's reading of the text
        declared = list(terms.values())[: speech_hints().hints_policy().max_terms]
        kept = {entry["term"] for entry in declared}
        mentions = [m for m in mentions if m["term"] in kept and m["stop"] > m["first"]]
        if not mentions:
            continue
        excerpts.append(
            Excerpt(call, number, turn.start, turn.end, reference_text, tuple(declared), tuple(mentions))
        )
    return excerpts


# ---------------------------------------------------------------------------------- loading a call


def load_labels(recipes: dict, recipes_dir: Path) -> dict[str, str]:
    return json.loads((recipes_dir / recipes["labels"]).read_text(encoding="utf-8"))["labels"]


def load_call(corpus: dict, call: str, cache: Path, labels: dict[str, str]) -> tuple[list[Word], list[Turn], dict[str, str]]:
    files = call_files(call)
    words = parse_nlp(fetch(corpus, files["nlp"], cache).read_text(encoding="utf-8"))
    turns = parse_rttm(fetch(corpus, files["rttm"], cache).read_text(encoding="utf-8"))
    sidecar = json.loads(fetch(corpus, files["tags"], cache).read_text(encoding="utf-8"))
    return words, turns, name_categories(sidecar, labels)


def corpus_calls(corpus: dict, cache: Path) -> list[str]:
    """Every call of the corpus, from its metadata table."""
    table = fetch(corpus, "earnings21/earnings21-file-metadata.csv", cache).read_text(encoding="utf-8")
    return sorted(row["file_id"] for row in csv.DictReader(io.StringIO(table)))


# ----------------------------------------------------------------------------------------- split


def plan_split(eligible: dict[str, list[Excerpt]], every_call: list[str], selection: dict) -> dict:
    """Development and held-out calls, by call, about `target_seconds` of audio each, and the channel members.

    Calls are shuffled with the fixed seed. Development fills first, then held-out, each from the next calls
    in that order, so no call sits in both and one company's names stay on one side. A call contributes its
    first excerpts, in turn order, up to `per_call_seconds`. Every mapped call that is on neither side is a
    member: its turns are decoded without hints, so a channel's notes link what a decode got right. Every
    other call is the pool: its names feed the vaults and the distractors, and its audio is never used.
    """
    usable = sorted(call for call, excerpts in eligible.items() if excerpts)
    random.Random(selection["seed"]).shuffle(usable)

    def first_turns(call: str) -> tuple[list[int], float]:
        taken, seconds = [], 0.0
        for excerpt in eligible[call]:
            if taken and seconds + excerpt.seconds > selection["per_call_seconds"]:
                break
            taken.append(excerpt.turn)
            seconds += excerpt.seconds
        return taken, seconds

    chosen: dict[str, dict[str, list[int]]] = {"dev": {}, "heldout": {}}
    totals = {"dev": 0.0, "heldout": 0.0}
    for call in usable:
        side = "dev" if totals["dev"] < selection["target_seconds"] else "heldout"
        if totals[side] >= selection["target_seconds"]:
            break
        chosen[side][call], seconds = first_turns(call)
        totals[side] += seconds
    used = set(chosen["dev"]) | set(chosen["heldout"])
    members = {call: first_turns(call)[0] for call in usable if call not in used}
    return {
        "dev": chosen["dev"],
        "heldout": chosen["heldout"],
        "members": members,
        "pool": sorted(set(every_call) - used - set(members)),
        "seconds": {side: round(total, 1) for side, total in totals.items()},
    }


def cmd_plan(args: argparse.Namespace) -> None:
    """Write the call lists into `hints-dev.json` and `hints-heldout.json`."""
    dev_path = HERE / "hints-dev.json"
    dev = json.loads(dev_path.read_text(encoding="utf-8"))
    cache = Path(args.cache)
    labels = load_labels(dev, HERE)
    calls = corpus_calls(dev["corpus"], cache)
    eligible, unmapped = {}, []
    for call in calls:
        words, turns, categories = load_call(dev["corpus"], call, cache, labels)
        excerpts = excerpts_of_call(call, words, turns, categories, dev["selection"])
        if excerpts is None:
            unmapped.append(call)
        else:
            eligible[call] = excerpts
    split = plan_split(eligible, calls, dev["selection"])
    dev["calls"] = {call: turns for call, turns in sorted(split["dev"].items())}
    dev["member_calls"] = {call: turns for call, turns in sorted(split["members"].items())}
    dev["pool_calls"] = split["pool"]
    # Written, never read: nothing in these tools opens the held-out list, so a development run cannot see it.
    heldout = {
        "name": "hints-heldout",
        "split": "heldout",
        "description": HELDOUT_NOTE,
        "corpus": dev["corpus"],
        "labels": dev["labels"],
        "selection": dev["selection"],
        "calls": {call: turns for call, turns in sorted(split["heldout"].items())},
    }
    for path, value in ((dev_path, dev), (HERE / HELDOUT_FILE, heldout)):
        path.write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"calls {len(calls)}, mapped {len(eligible)}, unmapped {len(unmapped)}", file=sys.stderr)
    print(f"dev {len(split['dev'])} calls {split['seconds']['dev']} s; held-out {len(split['heldout'])} calls "
          f"{split['seconds']['heldout']} s; members {len(split['members'])} calls; pool {len(split['pool'])} calls")


# ------------------------------------------------------------------------------------------ cutting


def cut_audio(path: Path, windows: list[tuple[float, float]]) -> list[list]:
    """The 16 kHz mono 16-bit samples of each (start, end) second window of an audio file, decoded in one pass."""
    import av
    import numpy as np

    rate = run.SAMPLE_RATE
    bounds = [(round(a * rate), round(b * rate)) for a, b in windows]
    pieces: list[list] = [[] for _ in windows]
    state = {"position": 0}

    def take(resampled) -> None:
        chunk = resampled.to_ndarray().reshape(-1)
        for piece, (start, stop) in zip(pieces, bounds, strict=True):
            lo, hi = max(start, state["position"]), min(stop, state["position"] + len(chunk))
            if lo < hi:
                piece.append(chunk[lo - state["position"] : hi - state["position"]])
        state["position"] += len(chunk)

    container = av.open(str(path))
    try:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                take(resampled)
        for resampled in resampler.resample(None):  # the resampler's own buffered tail
            take(resampled)
    finally:
        container.close()
    return [np.concatenate(piece) if piece else np.zeros(0, dtype=np.int16) for piece in pieces]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="write the development and held-out call lists")
    plan.add_argument("--cache", default=str(DEFAULT_CACHE))
    plan.set_defaults(func=cmd_plan)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
