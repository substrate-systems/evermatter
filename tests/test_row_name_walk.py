"""The walk over a message finds exactly the stretches that keying each stretch by itself finds."""

import bisect
import random
import unicodedata

import pytest

from evermatter import row_names, text_scripts
from evermatter.record_words import RUN_CHARACTERS_PER_WORD
from evermatter.row_names import APOSTROPHES, MAX_WORDS, TURN_WORDS, Stretch, fold, keys

STOPS = frozenset({"the", "of", "a", "is"})


# ------------------------------------------------------------------ every stretch, keyed by itself


def every_piece(text):
    start, run = None, False
    for at, c in enumerate(text):
        if c in APOSTROPHES or unicodedata.category(c).startswith("M"):
            continue
        follows = text_scripts.is_scriptio_continua(c)
        if start is not None and (run or follows or not c.isalnum()):
            yield start, at, run
            start = None
        if start is None and c.isalnum():
            start, run = at, follows
    if start is not None:
        yield start, len(text), run


def every_stretch(texts, stops):
    found = {}
    left, cut = TURN_WORDS, False
    for source, text in enumerate(texts):
        pieces = []
        run_size = 0
        for start, end, run in every_piece(text):
            run_size = run_size + 1 if run and pieces and pieces[-1][1] == start else int(run)
            if not run or run_size % RUN_CHARACTERS_PER_WORD == 1:
                if not left:
                    cut = True
                    break
                left -= 1
            while end > start and text[end - 1] in APOSTROPHES:
                end -= 1
            pieces.append((start, end, run))
        for i, (start, _, _) in enumerate(pieces):
            before = text[pieces[i - 1][1]:start] if i else ""
            initial = not i or any(c in ".!?。！？\n" for c in before)
            size = real = run_size = 0
            for j in range(i, len(pieces)):
                at, end, run = pieces[j]
                run_size = run_size + 1 if run and j > i and pieces[j - 1][1] == at else int(run)
                if not run or run_size % RUN_CHARACTERS_PER_WORD == 1:
                    size += 1
                if size > MAX_WORDS:
                    break
                apostrophe = max((k for k in range(at, end) if text[k] in APOSTROPHES), default=at)
                for last in ([apostrophe, end] if apostrophe > at else [end]):
                    raw = text[start:last]
                    variants = keys(raw, stops)
                    if not variants or variants[0].replace(" ", "").isdecimal():
                        continue
                    weight = int(run_size % RUN_CHARACTERS_PER_WORD == 1) if run else int(fold(text[at:last]) not in stops)
                    alone = i == 0 and j + 1 == len(pieces) and not cut
                    weak = raw.lower() == raw.upper() or any(c.isupper() for c in raw) and (not initial or alone)
                    likely = real + weight > 1 or weak or alone
                    found.setdefault(variants[0], []).append(Stretch(source, start, last, raw, real + weight, weak, likely))
                real += int(run_size % RUN_CHARACTERS_PER_WORD == 1) if run else int(fold(text[at:end]) not in stops)
    return found, cut


# ------------------------------------------------------------------ the walk


class Index:
    def __init__(self, names):
        self.keys = sorted(names)
        self.asked = 0

    def __call__(self, asked, nearest):
        self.asked += len(asked)
        for key in asked:
            at = bisect.bisect_left(self.keys, key)
            nearest[key] = self.keys[at] if at < len(self.keys) else ""
        return True


def same(texts, names, every, cut):
    held, short = row_names.held_stretches(texts, STOPS, Index(names))
    assert list(held.items()) == [(key, found) for key, found in every.items() if key in names], texts
    assert short == cut
    return held


WORDS = ["the", "of", "Lantern", "lantern", "Hour", "Dr", "Quill", "12", "1984", "É", "été", "Straße", "ΣΑΣ", "Ёж", "naïve",
         "a", "Is", "x" * 160, "Мир", "נר", "نور", "क्षि", "ﬁn", "①", "½", "3½", "ß", "İ", "ŉ", "ﷺ", "ﱞ", "Ａｂ", "ᾳ"]
RUNS = ["青", "空", "文", "庫", "あ", "ガ", "カ", "か\u3099", "ｶ", "ﾞ", "ﾟ", "ﾊ", "ー", "ｰ", "々", "ヿ", "ゟ", "㈠", "㊀", "㆒", "一", "〇",
        "가", "각", "ᄀ", "ᅡ", "ᆨ", "ㄱ", "ㅏ", "ￂ", "ﾡ", "น", "้", "ำ", "า", "ກ", "ຳ", "ໜ", "ຫ", "မ", "ြ", "ខ", "្", "ﾠ", "豈", "𠮷"]
SIGNS = [" ", " ", " ", " ", "  ", ". ", "! ", "。", "\n", "-", ", ", "'", "’", "' ", "＇", "`", "´", "\u0301", "\u0345", " \u0301", "™", "™ ",
         "Ⓐ", "㍿", "℃", "¨", "゛", "・", "･", "_", "\u200d", "\ufe0f", "🙂", "(", ")", "\u20dd", "…", "⁄", " " * 299, "ु"]


def text_of(rng):
    kinds = rng.choice([(WORDS, SIGNS), (RUNS,), (RUNS, RUNS, SIGNS), (WORDS, SIGNS, RUNS, SIGNS), (WORDS, RUNS, SIGNS)])
    text = "".join(rng.choice(rng.choice(kinds)) for _ in range(rng.randrange(1, 40)))
    return unicodedata.normalize(rng.choice(["NFC", "NFD"]), text) if rng.random() < 0.4 else text


@pytest.mark.parametrize("seed", range(6))
def test_the_walk_finds_what_every_stretch_finds(seed):
    rng = random.Random(seed)
    for _ in range(60):
        texts = [text_of(rng) for _ in range(rng.choice([1, 2, 2, 3]))]
        every, cut = every_stretch(texts, STOPS)
        names, others = sorted(every), sorted(every_stretch([text_of(rng)], STOPS)[0])
        same(texts, set(names), every, cut)
        for share in (1, 3, 12):
            stored = {*rng.sample(names, min(len(names), share)), *rng.sample(others, min(len(others), 5))}
            same(texts, stored, every, cut)


@pytest.mark.parametrize("text", [
    "", "   ", "'", "The Lantern’s Hour", "Zorblex™ Pro and Zorblex Pro", "ｶﾞｽ灯", "น้ำตก", "낙무", "각", "ㄱㅏ", "L'été d'Émile's's", "ʼLantern ʼ, ʼꥥʼ",
    "青空文庫" * 12, "abc青空文庫def", "x" * 301 + " Lantern", "Lantern" + " " * 299 + "Hour", "x" * 299 + "'s", "x" * 300 + "'s Hour",
    "word " * 513, "word " * 511 + "Lantern Hour", "青" * 1537, "One two three four five six seven eight nine",
])
def test_each_stored_name_alone_is_found(text):
    every, cut = every_stretch(["Lantern", text], STOPS)
    names = sorted(every)
    same(["Lantern", text], set(names), every, cut)
    for name in names[:: max(1, len(names) // 12)]:
        assert name in same(["Lantern", text], {name}, every, cut)


def test_a_long_message_asks_few_questions():
    names = {f"quill {n}" for n in range(500)} | {"青空 空文 文庫"}
    english = Index(names)
    row_names.held_stretches([" ".join(f"word{n}" for n in range(500))], STOPS, english)
    assert english.asked == 500
    unspaced = Index(names)
    held, _ = row_names.held_stretches(["青空文庫は" + "".join(chr(0x4E00 + n % 700) for n in range(1500))], STOPS, unspaced)
    assert list(held) == ["青空 空文 文庫"]
    assert unspaced.asked < 750


def test_what_was_found_stays_when_the_time_ends():
    index = Index({"quillmere", "winter lamp stand"})

    def late(asked, nearest):
        index(asked, nearest)
        return len(asked) > 2

    held, cut = row_names.held_stretches(["have we seen Quillmere or the Winter Lamp Stand"], STOPS, late)
    assert cut and list(held) == ["quillmere"]
