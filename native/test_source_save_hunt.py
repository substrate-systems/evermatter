"""Random and chosen calls of `save_source`, made by Python and by the engine, must store and answer the same.

Each case runs twice from one built vault, as `write_conformance --candidate served` runs its own cases: by Python, and by
Python's door with the engine behind it. Every row, file, log line and reply is compared. The cases come from here, so the
twins are processes of this file. A save that the engine hands back is Python's in both twins, and counts as not compared.

A longer run: ``python native/test_source_save_hunt.py SEED COUNT LAYOUT FOLDER [CLOCK|ZONE]``.
"""

from __future__ import annotations

import json
import os
import pickle
import random
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent / "benchmarks"))

from write_conformance import cases, cli, compare, score, served  # noqa: E402
from write_conformance.cases import READ, SAVED, Case, Step  # noqa: E402

from evermatter import save_audit  # noqa: E402

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

#: What tells a child of this file its case, and the first instant of its clock.
SPEC, CLOCK = "SOURCE_SAVE_CASE", "SOURCE_SAVE_CLOCK"
#: What a test makes of the generator.
SEED, COUNT = 12, 6
#: The vault of `write_conformance` that every case starts from.
FIXTURE = "open"


def keep(title: str, content: str, *, kind: str = "app-note", **more: Any) -> Step:
    return Step("save_source", {"title": title, "source_kind": kind, "content": content, **more}, SAVED)


def proof(name: str, text: str) -> Step:
    """A text for a folder of Evidence that the owner protects."""
    return Step("save_evidence", {"scope": "Harbor watch", "category": "Tar", "name": name, "text": text}, "READONLY_PROTECTED")


def search(query: str) -> Step:
    return Step("search_memory", {"query": query}, READ)


def by_hand(change: Callable[[dict[str, str]], dict[str, str | None]]) -> Step:
    """An edit of the vault's pages: from all pages by path, to those that change; None removes one."""
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        from write_conformance import between

        from evermatter.cli_ops import OpError
        from evermatter.vault_store.write import Origin, PageDelete, PagePut, StoreChange, commit

        def work(writer: Any) -> None:
            rows = writer.connection.execute("SELECT path, body FROM store_pages")
            pages = {path: bytes(body).decode("utf-8", "replace") for path, body in rows}
            made = change(pages)
            assert made
            commit(writer, StoreChange(
                Origin.GOVERNED, "an edit by hand",
                puts=tuple(PagePut(path, text.encode()) for path, text in made.items() if text is not None),
                deletes=tuple(PageDelete(path) for path, text in made.items() if text is None)))

        try:
            between.with_writer(Path(os.environ["EVERMATTER_VAULT_PATH"]), work)
        except OpError as error:  # the store refuses a name that only differs in case from another; both twins do
            print("not written by hand:", error, flush=True)
        return {"query": "zzqx"}

    return Step("search_memory", arguments, READ)


def on_disk(files: Callable[[dict[str, str]], dict[str, str]]) -> Step:
    """Files that a person puts into the vault's folder: from all pages by path, to the text of each file."""
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        from write_conformance import between

        vault, pages = Path(os.environ["EVERMATTER_VAULT_PATH"]), {}
        between.with_writer(vault, lambda writer: pages.update(
            writer.connection.execute("SELECT path, CAST(body AS TEXT) FROM store_pages")))
        for path, text in files(pages).items():
            (vault / path).parent.mkdir(parents=True, exist_ok=True)
            (vault / path).write_text(text, encoding="utf-8")
        return {"query": "zzqx"}

    return Step("search_memory", arguments, READ)


def of_letter(pages: dict[str, str]) -> str:
    """The file name of the letter that a case kept first. A page of the same title and day would have the same one."""
    [name] = [path.rpartition("/")[2] for path in pages if path.endswith("-rope-price-list.md")]
    return name


RAW = "---\n{front}---\n\n# A page by hand\n\n## Capture\n\n{text}\n"
HEAD = "type: source\nevermatter_id: 00000000-0000-4000-8000-0000000{n:05x}\ntitle: Page {n}\nsource_type: app-note\ncaptured: 2026-03-09T10:00:00Z\n"

TITLES = [
    "Rope price", "rope  PRICE", "Rope: price", "Tar \"cold\" sale", "Mast # one", "Größe der Häfen", "e\u0301tude of ropes", "étude of ropes", "true", "2026-12-31", "1.50", "0x1f",
    "- dash first", "[bracket] first", "It's a rope", "“Rope” price", "100% hemp & tar", "back\\slash", "Rope\u2014price", "\u2160 ropes", "?!", "Sources", "index", "log",
    "Tar | pitch", "'quoted'", "a" * 120, "long words of rope " * 9, "港口 rope", "Ωmega", "x" * 99 + " y", "\U0001f331 seed", "\ufb01ne rope", "half \u00bd", "a\u200bb", " blank ends ", "Tar ]] pitch", "`code` title",
    "Harbor tide log", "null", "~", "Rope price 2", "Rope price-2", "a\u00a0b", "A.B.C", "...", "\u0130stanbul", "stra\u00dfe", "STRASSE", "Tar\uff07s price",
]
PIECES = [
    "Plain words of rope.", "- [finding] the rope is wet #harbor (yard)", "- [decision] sell tar ^b1", "## Observations", "## Relations", "- relates_to Harbor tide log", "| a | b |\n|---|---|\n| 1 | 2 |",
    "```\n- [finding] in a fence\n```", "---\ntitle: x\ntitle: y\n---", "# Heading", "#tag and #tag/sub", "see [text](https://h.invalid/a_(b)?q=1)", "> quote", "\tindent", "e\u0301 and é",
    "\u05e9\u05dc\u05d5\u05dd", "港口は開いている", "", "", "1,5", "a, b", "\ufeffbom", "x\x0by", "1" * 80, "The keeper met the pilot.", "due 2026-12-31", "*bold* _it_ ~~no~~", "$x$ %%y%%", "<b>html</b>", "- [ ] task",
    "supersedes:: x", "key: value", "## Capture", "<!-- note -->", "1. one\n2. two", "a\\\nb", "\u202eflip", "\U0001f331\U0001f469\u200d\U0001f680", "word " * 400,
]
RARE = ["\u2028", "a\x85b", "[md](Harbor%20tide%20log.md)", "https://i.invalid/%41b", "\\[[not", "[[Harbor tide log]]"]
TAGS = ["rope", "rope_yard", "é", "it's", 'say "x"', "2024", "true", "null", "a:b", "a,b", "#x", " harbor ", "", "ß", "back\\s", "1.5", "0", "-"]
HOSTS = ["https://k.invalid", "HTTPS://K.invalid:443", "http://k.invalid:80", "https://k.invalid:8443", "https://u@k.invalid"]
TAILS = ["", "/", "/a", "/A", "/a/", "/a?", "/a?x=1", "/a?x=1#f", "/a#f", "/?x=1", "?x=1", "/a b", "/ä", "/a;p", "//a", "/a?x=[1]", "/a:b"]
WHYS = ["Asked twice", "a: b # c", "line one\nline two", "\n\n padded \n", "é" * 285, "word " * 60, "- [finding] in why #why", "## Head", "  > in", "`tick`", "\"q\"", "a\r\nb", "\\n", "x" * 277 + "éé]]", " "]
KINDS = ["app-note", "correspondence", "session", "book", "article", "manual-documentation", "official-guidance", "dataset-export", "webpage-snapshot"]
DOMAINS = ["finance", "travel", "food", "business"]

#: Writes a second project into the registry, so that the engine takes it from then on.
YARD = Step("create_note", {"title": "Buoy yard plan", "content": "Paint the buoys.\n\n## Observations\n- [decision] Paint them red #buoys",
                            "type": "insight", "project": "buoy-yard", "unlinked_reason": "An invented plan."}, SAVED)


def generated(seed: int, count: int, layout: str) -> list[Step]:
    """Random saves, with edits by hand, corrections and other writers between them. A text or an address may come again."""
    r = random.Random(f"{seed}/{layout}")
    texts: list[str] = []
    urls: list[str] = []
    titles = r.sample(TITLES, 14)
    steps: list[Step] = [YARD]

    def text() -> str:
        if texts and r.random() < 0.07:
            return r.choice(["", " ", "\n"]) + r.choice(texts) + r.choice(["", "\n", "\r\n"])
        parts = [r.choice(RARE if r.random() < 0.01 else PIECES) for _ in range(r.choice([1, 2, 3, 6]))]
        made = r.choice(["\n", "\n\n", "\r\n", "\n"]).join([*parts, f"Number {r.randrange(10**6)}."])
        if r.random() < 0.3:
            r.shuffle(parts)
            made = f"Number {r.randrange(10**6)}.\n" + "\n".join(parts)
        texts.append(made)
        return made

    def url() -> str:
        if urls and r.random() < 0.2:
            return r.choice(urls)
        made = r.choice(HOSTS) + r.choice(["", f"/{r.randrange(50)}"]) + r.choice(TAILS)
        urls.append(made)
        return made

    def save() -> Step:
        title = r.choice(titles)
        kind = r.choice(KINDS)
        more: dict[str, Any] = {}
        if kind == "article" or r.random() < 0.3:
            more["url"] = url()
        if r.random() < 0.4:
            more["tags"] = [r.choice(TAGS) for _ in range(r.choice([0, 1, 2, 3]))]
        if r.random() < 0.3:
            more["why"] = r.choice(WHYS)
        if r.random() < 0.3:
            more["domain"] = r.choice(DOMAINS)
        if r.random() < 0.2:
            more["projects"] = r.choice([["harbor"], ["harbor", "buoy-yard"], ["buoy-yard", "harbor", "buoy-yard"], [], ["buoy-yard"]])
        if r.random() < 0.1:
            more["document_form"] = r.choice(["excerpt", "abstract", " "])
        step = keep(title, text(), kind=kind, **more)
        if r.random() < 0.12:
            name = f"Sources/{r.choice(['App notes', 'Correspondence', 'Ice papers'])}/Another {r.randrange(10**6)}"
            same = r.choice([step.arguments["content"], "Other words."])
            front = f"url: {json.dumps(more['url'])}\n" if "url" in more and r.random() < 0.5 else ""
            step = step._replace(meanwhile=(cases.Edit(name, None, RAW.format(front=HEAD.format(n=r.randrange(10**4)) + front, text=same)),))
        return step

    def fix() -> Step:
        """A correction of some page, with new words."""
        def arguments(replies: list[Any]) -> dict[str, Any]:
            import sqlite3

            from evermatter.collection_store import connection

            with sqlite3.connect(f"{connection.store_path(Path(os.environ['EVERMATTER_VAULT_PATH'])).as_uri()}?mode=ro", uri=True) as conn:
                rows = conn.execute("SELECT path, sha256 FROM store_pages WHERE path LIKE '%Sources/%' AND path NOT LIKE '%index.md'"
                                    " AND path NOT LIKE '%\\_Sources/%' ESCAPE '\\' ORDER BY path").fetchall()
            path, digest = rows[pick % len(rows)]
            return {"title": title, "source_kind": kept(title), "content": words, "url": f"https://fix.invalid/{pick}",
                    "options": {"correction": {"supersedes": path, "expected_hash": digest, "reason": "A wrong count."}}}
        pick, title, words = r.randrange(100), r.choice(titles), text()
        return Step("save_source", arguments, SAVED)

    def hand() -> Step:
        what, pick, words, n = r.randrange(12), r.randrange(10**6), text(), r.randrange(10**4)
        address, _ = url(), r.choice(titles).strip()

        def change(pages: dict[str, str]) -> dict[str, str | None]:
            root = next(p for p in pages if p.endswith("Sources/index.md") and "_" not in p).removesuffix("Sources/index.md")
            mine = sorted(p for p in pages if p.startswith(f"{root}Sources/") and not p.endswith("index.md"))
            some = mine[pick % len(mine)] if mine else None
            sources, front, journal = (f"{root}{name}" for name in ("Sources/index.md", "index.md", "log.md"))
            if what in (0, 1) and some:
                return {some: None}
            if what == 2 and some:
                return {some: None, some.rpartition("/")[0] + f"/Moved {n}.md": pages[some]}
            if what == 3 and some:
                return {some: pages[some].replace("---\n", "---\nstatus: superseded\n", 1)}
            if what == 4 and some:
                return {some: pages[some].replace("---\n", f"---\nurl: {json.dumps(address)}\nurl: https://two.invalid/{n}\ntitle: Twice\n", 1)}
            if what == 5:
                return {f"{root}Sources/App notes/{n} by hand.md": RAW.format(front=HEAD.format(n=n) + f"url: {json.dumps(address)}\ntags: [Rope, tides]\n", text=words)}
            if what == 6:
                return {f"{root}Sources/App notes/2026-03-10-Rope-Price.md": RAW.format(front=HEAD.format(n=n), text=words)}
            if what == 7:
                return {sources: pages[sources].replace("## Recent captures\n\n", "## Recent captures\n\n" + "".join(f"- 2025-01-01 — by hand {n + i}\n" for i in range(n % 60 + 1)), 1)}
            if what == 8:
                return {front: pages[front].replace("Cap: 50. -->\n\n", "Cap: 50. -->\n\n" + "".join(f"- 2025-01-01 — by hand {n + i} é ]] {words[:20].splitlines()[:1]}\n" for i in range(n % 60 + 1)), 1)}
            if what == 9:
                return {front: pages[front] + f"\nBy hand {n}\n\n- Sources: none\n"}
            if what == 10:
                return {journal: pages[journal].replace("\n---\n", f"\nBy hand {n}\n\n---\n", 1)}
            return {f"{root}Sources/Old papers/_x/{n}.md": words, f"{root}Sources/Old papers/y/{n} b.md": words + "."}

        return by_hand(change)

    for _ in range(count):
        chance = r.random()
        steps.append(save() if chance < 0.82 else fix() if chance < 0.83 else hand() if chance < 0.97 else search("rope"))
    return steps


def kept(title: str) -> str:
    """The one kind of a title, and of the titles that Python would number from it."""
    return random.Random(slug_of(title).removesuffix("-2")).choice(KINDS[:4])


def slug_of(title: str) -> str:
    from evermatter.vault import slugify_title
    return slugify_title(title)


CHOSEN = {
    "two_kinds": (keep("Rope price list", "Two coins."), keep("Rope price list", "Three coins.", kind="correspondence")),
    "excluded_twin": (
        on_disk(lambda _pages: {"_access.yaml": "excluded: [Private]\n"}),
        keep("Rope price list", "Two coins.", kind="correspondence"),
        by_hand(lambda pages: {
            next(path for path in pages if path.endswith(of_letter(pages))): None,
            f"Private/{of_letter(pages)}": "Another price.\n"}),
        keep("Rope price list", "Three coins."),
    ),
    "protected_folders": (
        keep("Rope price list", "Two coins."),
        on_disk(lambda _pages: {"_access.yaml": "readonly: [Sources/App notes, Evidence]\n"}),
        keep("Tar price list", "Three coins.")._replace(expect="READONLY_PROTECTED"),
        proof("tar-count.txt", "Nineteen barrels."),
        keep("Oar price list", "Four coins.", kind="correspondence"),
    ),
    "loose_twin": (
        keep("Rope price list", "Two coins.", kind="correspondence"),
        on_disk(lambda pages: {
            f"{folder}/{of_letter(pages)}": "A copy.\n" for folder in ("Records/Harbor charts/_archive", ".old")}),
        by_hand(lambda pages: {next(path for path in pages if path.endswith(of_letter(pages))): None}),
        keep("Rope price list", "Three coins."),
    ),
    "wide_apostrophe": (keep("Tar\uff07s price", "Tar cost two coins."),),
    "line_separator": (keep("Rope ladder", "The first line.\u2028The second line."),),
}


def registered(spec: str) -> Case:
    """The case that ``spec`` names: a chosen one, or the seed, the count and the layout of a generated one."""
    seed, _, rest = spec.partition(":")
    count, _, layout = rest.partition(":")
    case = Case(f"save_source/{seed}", CHOSEN[seed] if seed in CHOSEN else generated(int(seed), int(count), layout))
    cases.BY_ID[case.id] = case
    return case


def process(arguments: list[str], log: Path, told: dict[str, str], hash_seed: str = "0") -> None:
    """A child process of `write_conformance` that knows the cases of this file."""
    path = os.pathsep.join([str(HERE.parent.parent / "benchmarks"), *filter(None, [os.environ.get("PYTHONPATH")])])
    environment = {**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": hash_seed, **told}
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, str(HERE), "child", *arguments], env=environment, stdout=stream,
                              stderr=subprocess.STDOUT, timeout=600, check=False)
    assert done.returncode == 0, log.read_text(encoding="utf-8")[-3000:]


class Vault:
    """A built vault, which every comparison copies. It is always served from the folder in which it was built."""

    def __init__(self, layout: str, folder: Path, clock: str = "") -> None:
        self.layout, self.folder = layout, folder
        self.told = dict(zip((CLOCK, "TZ"), clock.split("|"), strict=False)) if clock else {}
        process(["--work", str(folder / "run"), "--build", FIXTURE, "--layout", layout], folder / "build.log", self.told)
        (folder / "run").rename(folder / "built")

    def compared(self, spec: str) -> score.Run:
        """What the engine and Python did with the case that ``spec`` names."""
        case, apart, twins = registered(spec), compare.taken_apart, {}
        for twin, more in (("reference", []), ("candidate", ["--served", "--reference", str(self.folder / "reference.pickle")])):
            shutil.copytree(self.folder / "built", self.folder / "run", symlinks=True)
            file = self.folder / f"{twin}.pickle"
            process(["--work", str(self.folder / "run"), "--out", str(file), "--unadvised", "--case", case.id, *more],
                  self.folder / f"{twin}.log", {**self.told, SPEC: spec}, cli._HASH_SEEDS[twin])
            twins[twin] = pickle.loads(file.read_bytes())
            shutil.rmtree(self.folder / "run")

        def taken_apart(values: dict[str, Any], *, is_file: bool) -> dict[str, Any]:
            """A secret can begin like a pickle by chance, as one in 256 does. It is compared as it is."""
            found: dict[str, Any] = {}
            for name, value in values.items():
                try:
                    found |= apart({name: value}, is_file=is_file)
                except (ValueError, EOFError, pickle.UnpicklingError):
                    found[name] = value
            return found

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(compare, "taken_apart", taken_apart)
            return score.score(FIXTURE, twins["reference"], twins["candidate"], cli.SERVED, self.layout)


@pytest.fixture(scope="module")
def vault(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Vault:
    return Vault(request.param, tmp_path_factory.mktemp(request.param))


def differences(run: score.Run, begins: str = "") -> list[str]:
    """What the engine stored or answered otherwise, of the classes whose name ``begins`` so. A text that comes again is
    answered with the page that has it, by both, and that answer proves no save: this alone is no difference."""
    found = [f"{diff.cls}: step {step.at.step}: {diff.example}" for step in run.steps for diff in step.diffs]
    is_reuse = re.compile(r"(unproved:|[^:]*: python itself:).*Already saved", re.DOTALL).match
    return [line for line in [*found, *run.broken] if line.startswith(begins) and not is_reuse(line)]


def by_core(run: score.Run) -> int:
    return sum(step.python_made is None for step in run.steps if step.command != "opening")


def in_a(layout: str) -> pytest.MarkDecorator:
    return pytest.mark.parametrize("vault", [layout], indirect=True)


@in_a("root")
def test_a_title_kept_under_two_kinds_is_listed_with_two_links(vault: Vault) -> None:
    """A person keeps "Rope price list" as a note and, on the same day, as a letter, in a vault filed by kind alone. The
    list of sources then shows one link twice, and a click on the letter's line opens the note, or either of the two.
    Python writes the letter's line with its folder, because another page has the name."""
    run = vault.compared("two_kinds")
    assert by_core(run) == 2
    assert differences(run, "vault.bytes") == []
    assert differences(run) == []


@in_a("root")
def test_a_page_in_an_excluded_folder_keeps_the_link_long(vault: Vault) -> None:
    """A person keeps a folder out of Evermatter's reach, and a page in it has the name of a new one. An editor still lists
    both, so a short link in the list of sources can open the wrong one. Python saves for a vault that excludes a
    folder, because no name may lead to a page there."""
    run = vault.compared("excluded_twin")
    assert differences(run) == []
    assert by_core(run) == 0


@in_a("root")
def test_a_protected_folder_takes_no_new_page(vault: Vault) -> None:
    """A person protects two folders with `readonly`. Python then refuses a new page there and names the rule, so a core
    that saves one breaks a promise to the owner. A new page beside those folders is still the core's."""
    run = vault.compared("protected_folders")
    assert differences(run) == []
    assert by_core(run) == 2


@in_a("root")
def test_a_file_that_python_does_not_list_leaves_the_link_short(vault: Vault) -> None:
    """A person has copies of a page in an archive folder of a collection and in a hidden one, which Python does not count.
    A longer link in the list of sources would be another text than Python's for the same save."""
    run = vault.compared("loose_twin")
    assert by_core(run) == 2
    assert differences(run) == []


@in_a("nested")
def test_a_wide_apostrophe_leaves_the_name_as_python_leaves_it(vault: Vault) -> None:
    """A person keeps a page whose title has the wide apostrophe of an Asian keyboard, U+FF07. Another name than Python's
    gives the same save another path, link and citation by who made it."""
    run = vault.compared("wide_apostrophe")
    assert by_core(run) == 1
    assert differences(run, "vault") == []
    assert differences(run) == []


@in_a("nested")
def test_the_audit_reads_the_journal_of_a_text_with_a_line_separator(vault: Vault) -> None:
    """A person keeps a text with U+2028, as a copy from a web page can have. The save is right, but the daily audit
    leaves the save out and calls itself incomplete, when it takes the character for the end of the journal's line."""
    run = vault.compared("line_separator")
    assert by_core(run) == 1 and differences(run) == []
    assert run.audit["saves_unread"] == {}
    assert run.audit["state"] in save_audit.SOUND


@pytest.mark.parametrize("vault", ["root", "nested"], indirect=True)
def test_generated_saves_are_stored_and_answered_as_python_does(vault: Vault) -> None:
    """Catches any row, file, log line or answer of the engine that is not Python's, the shapes of the three
    faults above included. Fails when the engine made too few of the saves to say anything."""
    run = vault.compared(f"{SEED}:{COUNT}:{vault.layout}")
    assert differences(run) == []
    assert by_core(run) >= 4, [step.python_made for step in run.steps]


def main(arguments: list[str]) -> int:
    if arguments[0] != "child":
        seed, count, layout, out, *clock = arguments
        Path(out).mkdir(parents=True)
        run = Vault(layout, Path(out).resolve(), *clock).compared(f"{seed}:{count}:{layout}")
        print("\n".join([*differences(run), f"{by_core(run)} of {len(run.steps) - 1} steps by the engine"]))
        return 0
    from datetime import datetime

    from write_conformance import child, sources

    if CLOCK in os.environ:
        sources.START = datetime.fromisoformat(os.environ[CLOCK])
    if SPEC in os.environ:
        registered(os.environ[SPEC])
    return child.main(arguments[1:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
