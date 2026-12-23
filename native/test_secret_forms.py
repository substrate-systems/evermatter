"""The engine gives back every text from which Python takes a credential before it saves it.

Each form of Python's own list goes through both, in its samples and in thousands of small changes to them. For a form
whose regex the engine knows, both must say the same. For any other form the engine must give back every text that
holds the form's words.

Run it with ``PYTHONPATH=src:benchmarks pytest native/test_secret_forms.py``. It needs the engine's test binary, as
`test_note_plans.py` does.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_note_plans import binary  # noqa: F401

from evermatter import episode_capture
from evermatter.governance import capture_redaction, scrubber

DRIVER = "save::secrets::tests::look_for_the_secrets"
FORMS = {form.name: form for form in scrubber.CREDENTIAL_PATTERNS}
#: The forms that the engine matches itself. A form that Python changes leaves this list, and the test says so.
KNOWN = {
    "aws_access_key_id", "aws_secret_access_key", "github_token", "github_fine_grained_pat", "compact_jwt",
    "bearer_credential", "labelled_secret_assignment", "sk_provider_token", "slack_token", "google_api_key",
}
#: What stands in for a blank, a letter or a sign: line breaks, blanks and letters outside ASCII, and the letters that
#: `re` takes for `i`, `k` and `s` when case does not count.
SIGNS = ["\n", "\r\n", "\u2028", "\x1c", "\xa0", "\u200b", " ", "\t", "-", "_", ".", "/", "+", "=", ":", "'", '"', "a",
         "Z", "7", "\xe9", "\u0301", "\u0130", "\u0131", "\u017f", "\u212a", "\u6e2f", "\u0665", "\xb2", "\U0001d7d8",
         "\U0001f6a2"]
#: What stands before or after a credential in a text.
AROUND = ["", "The key: ", "https://pier.example/a?q=", "https://pier.example/", "pier:", "a+", "x&y="]


def _long_numbers(text: str) -> bool:
    """Whether the text may hold a card number: the engine gives back each run of so many digits."""
    runs = re.split(r"[^\d\u00a0 \-\u00b2]", text)
    return any(sum(sign.isnumeric() for sign in run) >= 14 for run in runs)


def _changed(sample: str) -> Iterator[str]:
    """The sample and texts next to it: each sign put in, put in the place of another, and left out, at every place."""
    yield from (sample, sample.upper(), sample.lower(), sample.title(), sample.swapcase())
    yield from (sample[:end] for end in range(len(sample)))
    yield from (sample[start:] for start in range(1, len(sample)))
    for place in range(len(sample) + 1):
        yield sample[:place] + sample[place + 1:]
        for sign in SIGNS:
            yield sample[:place] + sign + sample[place:]
            yield sample[:place] + sign + sample[place + 1:]
    for sign in SIGNS:
        yield sample + sample[-1] + sign
        yield re.sub(r"[-_ ]", lambda _, sign=sign: sign, sample)
        yield from (sample.replace(letter, sign).replace(letter.upper(), sign) for letter in "iks")


def _look(binary: str, file: Path, forms: list[Any], texts: list[str]) -> dict[str, Any]:  # noqa: F811
    secrets = [[list(form.anchors), list(form.also_requires), form.pattern] for form in forms]
    file.write_text(json.dumps({"secrets": secrets, "texts": texts}), encoding="utf-8")
    run = subprocess.run([binary, DRIVER, "--exact", "--ignored"], capture_output=True, text=True, timeout=300,
                         env={**os.environ, "EVERMATTER_SECRET_TEXTS": str(file)})
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    return json.loads(file.with_suffix(".made").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", FORMS)
def test_a_text_with_a_credential_goes_back_to_python(binary, tmp_path, name):  # noqa: F811
    """Catches a credential that the engine would store, because it is split by a line break, stands next to a letter
    outside ASCII or is written in another case; and a plain text that the engine gives back because it holds a word."""
    form = FORMS[name]
    texts = list(dict.fromkeys(text for sample in form.samples for text in _changed(sample)))
    made = _look(binary, tmp_path / "texts.json", list(FORMS.values()), texts)
    assert made["known"] == [name in KNOWN for name in FORMS]

    removed = [bool(capture_redaction.redact(text).removed) for text in texts]
    assert True in removed and False in removed
    both = list(zip(texts, removed, (found for found, _ in made["found"]), strict=True))
    assert [text for text, is_removed, is_found in both if is_removed and not is_found] == []
    if name in KNOWN:
        needless = [text for text, is_removed, is_found in both if is_found and not is_removed]
        assert [text for text in needless if not _long_numbers(text)] == []


@pytest.mark.parametrize("name", FORMS)
def test_a_recap_with_a_credential_goes_back_to_python(binary, tmp_path, name):  # noqa: F811
    """Catches a recap that the engine would keep and Python refuses, because the credential stands in a part of a link
    or behind the plus signs of a form."""
    samples = [text for sample in FORMS[name].samples for text in (sample, re.sub(r"\s", "+", sample), sample + "=")]
    ends = ["", " and", "&b=c", "#d", "/e", ":f"]
    texts = [f"{before}{sample}{end}" for sample in samples for before in AROUND for end in ends]
    texts = [episode_capture._line(text, "summary") for text in texts]
    made = _look(binary, tmp_path / "texts.json", list(FORMS.values()), texts)
    refused = [scrubber.scrub_text(text)[1] for text in texts]
    assert True in refused
    both = zip(texts, refused, (found for _, found in made["found"]), strict=True)
    assert [text for text, is_refused, is_found in both if is_refused and not is_found] == []


class _Later:
    anchors = ("pier-", "dock-")
    also_requires = ("!",)
    pattern = r"\b(?:pier|dock)-[^!]*!"


def test_a_form_that_the_engine_does_not_know_goes_by_its_words(binary, tmp_path):  # noqa: F811
    """Catches a form that Python gains or changes later, whose credentials the engine would let through."""
    texts = ["the pier-1!", "the pier-1", "PIER-1 !", "the dock-\n!", "a pier!"]
    made = _look(binary, tmp_path / "texts.json", [_Later()], texts)
    assert made["known"] == [False]
    assert [found for found, _ in made["found"]] == [True, False, True, True, False]
