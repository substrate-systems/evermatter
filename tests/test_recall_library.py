"""An optional library may order the pages of a recall's task context. It can only return what the recall gave it."""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page
from test_governance_egress import _external
from test_working_set_index import _seed_structure

from evermatter import lexstore, recall_library, working_set_runtime

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("cc") is None, reason="needs a C compiler to build a library, and a system that loads one")

MANIFEST = "Knowledge Base/Records/Depot Stock/_collection.md"
TURN = "Inspect the optical alignment before the workshop"
#: A library that answers each call with the bytes of a file, keeps the request that it got, and waits while told to.
SOURCE = """
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
static char *whole(const char *name, size_t *size) {
    FILE *held = fopen(name, "rb"); if (!held) return NULL;
    char *bytes = malloc(1 << 21); *size = fread(bytes, 1, 1 << 21, held); fclose(held); return bytes;
}
char *evermatter_choice_about(size_t *size) { return whole(FOLDER "/about.json", size); }
char *evermatter_choice(const char *given, size_t length, size_t *size) {
    FILE *kept = fopen(FOLDER "/request.json", "wb"); fwrite(given, 1, length, kept); fclose(kept);
    while (!access(FOLDER "/wait", F_OK)) usleep(5000);
    return whole(FOLDER "/answer.json", size);
}
void evermatter_choice_free(char *bytes, size_t size) { free(bytes); }
"""


class Made:
    """The library, its answer and the last request."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.path = folder, folder / "library.so"
        (folder / "library.c").write_text(SOURCE, encoding="utf-8")
        subprocess.run(
            ["cc", "-shared", "-fPIC", f'-DFOLDER="{folder}"', "-o", str(self.path), str(folder / "library.c")], check=True)
        self.path.chmod(0o700)
        self.about()

    def about(self, **values: object) -> None:
        (self.folder / "about.json").write_text(
            json.dumps({"interface": 1, "name": "sample", "version": "1", **values}), encoding="utf-8")

    def answers(self, answer: object) -> None:
        (self.folder / "answer.json").write_text(
            answer if isinstance(answer, str) else json.dumps(answer), encoding="utf-8")

    def picks(self, *refs: object) -> None:
        self.answers({"items": [{"ref": ref, "lead": at == 0} for at, ref in enumerate(refs)]})

    @property
    def request(self) -> dict | None:
        held = self.folder / "request.json"
        return json.loads(held.read_text(encoding="utf-8")) if held.exists() else None


@pytest.fixture
def made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Made:
    folder = tmp_path / "library"
    folder.mkdir()
    folder.chmod(0o700)
    library = Made(folder)
    monkeypatch.setattr(recall_library, "MOST_MS", 20_000)  # a busy test machine is not a slow library
    monkeypatch.setattr(recall_library, "_loaded", None)
    monkeypatch.setattr(recall_library, "outcomes", type(recall_library.outcomes)())
    monkeypatch.setenv(recall_library.ENV, str(library.path))
    return library


@pytest.fixture
def pages(vault: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_structure(vault)
    found = [
        _page(vault, "alignment-visit", body="Optical alignment workshop: the calibration appointment remains undecided.\n"),
        _page(vault, "alignment-target", body="Optical alignment needs the reference target.\n"),
    ]
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return found


def _leads(vault: Path, *caller: object) -> list[str]:
    return [lead["source_ref"] for lead in _activate(vault, *caller, turn=TURN, max_chars=8000)["task_context"]["candidates"]]


def _own(vault: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    with monkeypatch.context() as unset:
        unset.delenv(recall_library.ENV)
        return _leads(vault)


def test_the_library_returns_a_given_collection(
    vault: Path, pages: list[str], made: Made, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert MANIFEST not in _own(vault, monkeypatch), "control: the recall did not find it"
    made.picks(MANIFEST, pages[1])
    assert _leads(vault) == [MANIFEST, pages[1]]
    assert made.request["message"] == TURN and made.request["within_ms"] <= recall_library.MOST_MS
    given = {candidate["ref"]: candidate for candidate in made.request["candidates"]}
    assert given[pages[0]]["shown"] and not given[MANIFEST]["shown"]
    assert recall_library.outcomes == {"used": 1}


@pytest.mark.parametrize(("answer", "outcome"), [
    ({}, "declined"),
    ({"items": []}, "declined"),
    ({"items": {}}, "malformed"),
    ({"items": ""}, "malformed"),
    ("[" * 100_000, "failed"),
    ("not json", "not_json"),
    ([], "not_json"),
    ({"items": [{}]}, "malformed"),
    ({"items": 3}, "malformed"),
    ({"items": [{"ref": "Knowledge Base/Notes/elsewhere.md"}]}, "unknown_reference"),
    ({"items": [{"ref": ["a list"]}]}, "malformed"),
    ({"items": [{"ref": MANIFEST}, {"ref": MANIFEST}]}, "unknown_reference"),
    ("[" + " " * recall_library.MAX_ANSWER_BYTES + "]", "too_large"),
    ("", "not_json"),
], ids=["no_items", "no_item", "object", "text", "deep", "words", "list", "no_ref", "number", "unknown", "ref_list", "twice", "large", "empty"])
def test_any_other_answer_keeps_the_recall_as_it_is(
    vault: Path, pages: list[str], made: Made, monkeypatch: pytest.MonkeyPatch, answer: object, outcome: str,
) -> None:
    made.answers(answer)
    assert _leads(vault) == _own(vault, monkeypatch)
    assert recall_library.outcomes == {outcome: 1}


def test_a_caller_without_full_access_never_reaches_the_library(
    vault: Path, pages: list[str], made: Made, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    made.picks(MANIFEST)
    _activate(vault, _external(), turn=TURN, max_chars=8000)
    assert made.request is None and not recall_library.outcomes


def test_only_an_item_that_leads_goes_before_the_pages_that_the_request_names(
    vault: Path, pages: list[str], made: Made, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first: list[set[str]] = []
    monkeypatch.setattr(
        working_set_runtime, "prefer_named_task_notes", lambda _root, _turn, _leads, routed, *_rest: first.append(set(routed)))
    for lead in (False, True):
        made.answers({"items": [{"ref": pages[1]}, {"ref": MANIFEST, "lead": lead}]})
        assert _leads(vault) == [pages[1], MANIFEST], "control: both are served, in the library's order"
    assert first == [set(), {MANIFEST}]


def test_a_late_library_leaves_the_recall_its_pages_and_is_then_left_alone(
    vault: Path, pages: list[str], made: Made, monkeypatch: pytest.MonkeyPatch,
) -> None:
    own, slots = _own(vault, monkeypatch), threading.BoundedSemaphore(1)
    monkeypatch.setattr(recall_library, "_slots", slots)
    monkeypatch.setattr(recall_library, "MOST_MS", 200)
    made.picks(MANIFEST)
    (made.folder / "wait").touch()
    try:
        assert own and _leads(vault) == own
        assert recall_library.outcomes == {"too_slow": 1}
        start = time.monotonic()
        assert _pick() is None and time.monotonic() - start < 0.2
        assert recall_library.outcomes == {"too_slow": 1, "busy": 1}
    finally:
        (made.folder / "wait").unlink()
    assert slots.acquire(timeout=20), "the call that was given up ends and gives its place back"


def _pick() -> list[tuple[str, bool]] | None:
    return recall_library.pick(
        message="m", focus="", vector=[0.5], encoder="e", candidates=[{"ref": "a", "title": "A", "kind": "", "shown": True}],
        limit=1, left_ms=20_000)


def test_a_library_that_others_may_write_or_that_speaks_another_interface_is_not_loaded(made: Made) -> None:
    made.picks("a")
    made.path.chmod(0o720)
    assert _pick() is None
    made.path.chmod(0o700)
    made.folder.chmod(0o777)
    recall_library._loaded = None
    assert _pick() is None
    made.folder.chmod(0o700)
    for about in ({"interface": 2}, {"name": [], "interface": None}):
        made.about(**about)
        recall_library._loaded = None
        assert _pick() is None
    (made.folder / "about.json").write_text("[" * 100_000, encoding="utf-8")
    recall_library._loaded = None
    assert _pick() is None
    assert made.request is None and recall_library.outcomes == {"not_loaded": 5}
    made.about()
    recall_library._loaded = None
    assert _pick() == [("a", True)]


def test_a_missing_library_and_no_time_keep_the_recall(made: Made, monkeypatch: pytest.MonkeyPatch) -> None:
    made.picks("a")
    assert recall_library.pick(message="m", focus="", vector=None, encoder=None, candidates=[], limit=1, left_ms=5) is None
    monkeypatch.setenv(recall_library.ENV, str(made.folder / "absent.so"))
    assert _pick() is None
    assert recall_library.outcomes == {"no_time": 1, "not_loaded": 1}
    monkeypatch.delenv(recall_library.ENV)
    assert _pick() is None and recall_library.library() is None
