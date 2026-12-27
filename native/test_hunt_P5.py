"""Compare link suggestions and note scaffolds over generated vaults with Python's.

Python is the oracle, as in ``test_suggest_parity``. The generator makes small vaults and calls from a fixed seed and
compares each reply that the engine serves. A refusal is counted and is no difference. The tests below the generator
hold the differences that it and a reading of both sides once found. The engine now refuses each of them by name.
"""

from __future__ import annotations

import asyncio
import json
import random
import sqlite3
import sys
import time
from contextlib import closing
from difflib import unified_diff
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import test_search_hunt as hunt  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_parity import serving, settled  # noqa: E402
from test_suggest_parity import LINKS, engine_suggest, python_suggest  # noqa: E402

from evermatter import find, init, kbdir, read_engine_client  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# The shared fixtures isolate the tests here also without `-p conftest`, as in `test_search_hunt`.
for _name, _held in vars(hunt.conftest).items():
    if isinstance(_held, type(hunt.conftest._isolate_state_root)):
        globals().setdefault(_name, _held)


# --- The two sides ---------------------------------------------------------------------------


@pytest.fixture(params=["nested", "root"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault of each layout with the engine open on it."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield hunt.Side(root, engine_client, tmp_path / "log" / "queries.jsonl", hunt.LAYOUTS[request.param])


def asked(side: hunt.Side, args: dict) -> tuple[str, str, object]:
    """`served` or the reason of the refusal, how the engine's reply or its records differ from Python's, and that reply."""
    failed = None
    try:
        oracle = python_suggest(side.root, args)
    except ValueError as refusal:
        oracle, failed = None, str(refusal)
    served = engine_suggest(side.engine, side.root, args)
    if served.status != "served":
        return f"{served.status}:{served.reason}", "", oracle
    if failed is not None:
        return "served", f"Python refuses: {failed}\nThe engine answers: {json.dumps(served.reply)[:600]}", None
    ours, theirs = (json.dumps(reply, indent=1, ensure_ascii=False).split("\n") for reply in (served.reply, oracle))
    found = list(unified_diff(theirs, ours, "python", "engine", n=1, lineterm=""))
    return "served", "\n".join(found or unreleased(side.root, args, oracle, served.records)), oracle


def unreleased(root: Path, args: dict, oracle, records: list[dict]) -> list[str]:
    """What the door cannot release by the records: each part of the reply has one, at the page's stored revision."""
    held = [(record["path"], json.loads(record["fragment"])) for record in records]
    if isinstance(oracle, list):
        shown = [(item["path"], item) for item in oracle]
        # The page asked about comes first, with its title.
        held = held[1:] if args.get("path") else held
    else:
        shown = [*((path, path) for path in oracle["suggested_connections"]),
                 *((f"{item['path']}.md", item) for item in oracle["source_excerpts"])]
    found = [] if held == shown else [f"records {held}", f"shown {shown}"]
    with closing(sqlite3.connect(connection.store_path(root))) as store:
        for record in records:
            row = store.execute("SELECT revision FROM store_pages WHERE path = ?", (record["path"],)).fetchone()
            found += [] if row == (record["revision"],) else [f"revision of {record['path']}: {row}"]
    return found


# --- The generator ---------------------------------------------------------------------------

#: What a Source's front matter holds of its kind and its place, as importers and people leave them.
KINDS = ('"session"', "session", "article", "session", "Session", "7", "null", "''", "[session]", "2025-01-01", "true", "paper")
FACTS = ("tools", '"plant beds"', "7", "2025-02-04", "''", "null", "[tools]", "yes", "' tools '", "1.50", "caf\u00e9 " * 60)
PLACES = ("old/desk/rope.txt", "rope.txt", "./a//b/./c.txt", "a/..", "..", ".", "/desk/rope.txt", "a\\b.txt", " a/b ", "7", "null",
          "a/b/", "\u706f\u53f0/\u6599\u91d1.txt", "d" * 210 + "/x")
MARKS = ("\n", "\n", "\n\n", "\r\n", "\x0b", "\x0c", "\x1c", "\x1e", "\x85", "\u2028", "\u2029", "\n  ", "\n\t")
FENCES = ("```", "~~~", "````", "```text", "  ```", "\u00a0```", "``", "~~~~ x", "> ```")
HEADINGS = ("## Capture", "## Capture", "## Capture ", "## Capture\tx", "## Captured", "## Capture: desk", " ## Capture", "### Capture",
            "## Capture\u00a0x", "## capture")


def captured(rng: random.Random, flavour: hunt.Flavour, title: str, pages: dict[str, str]) -> str:
    """The text of one captured Source: its header, what stands above the capture, and the capture."""
    def words(low: int, high: int) -> str:
        return " ".join(hunt.some(rng, low, high, rng.choice((0, 0, 0.1)), flavour))

    fields = {"type": rng.choice(("source",) * 9 + ("Source", "insight", "null")), "title": rng.choice((title, json.dumps(title), json.dumps(f"Source: {title}")))}
    if rng.random() < 0.8:
        fields["exomem_id"] = f"00000000-0000-4000-8000-{rng.randint(1, 10 ** 11):012d}"
    for name, chance, values in (("source_type", 0.8, KINDS), ("domain", 0.4, FACTS), ("import_collection", 0.3, FACTS), ("collection_path", 0.4, PLACES),
                                 ("updated", 0.7, hunt.DATES[:4]), ("tags", 0.2, hunt.TAGS[:3])):
        if rng.random() < chance:
            fields[name] = values[0] if rng.random() < 0.4 else rng.choice(values)
    order = list(fields.items())
    rng.shuffle(order)
    lines = [f"# {title}", ""] if rng.random() < 0.8 else []
    lines += [words(1, 8) for _ in range(rng.randint(0, 2))]
    for _ in range(rng.choice((0, 1, 1, 1, 2))):
        lines += [rng.choice(HEADINGS) if rng.random() < 0.4 else HEADINGS[0], rng.choice(("", "", words(1, 4)))]
        for _ in range(rng.randint(0, 6)):
            kind = rng.random()
            lines.append(rng.choice(FENCES) if kind < 0.25 else hunt.link_to(rng, pages) if kind < 0.33
                         else words(1, rng.choice((6, 60, 400))) if kind < 0.95 else rng.choice(("\u00e9" * 3190, "e\u0301" * 420, "\U0001f41a" * 401, " " * 3300 + "end")))
    body = "".join(line + (rng.choice(MARKS) if rng.random() < 0.15 else "\n") for line in lines)
    text = "---\n" + "".join(f"{name}: {value}\n" for name, value in order) + "---\n\n" + body
    return text.replace("\r\n", "\n").replace("\n", "\r\n") if rng.random() < 0.06 else text


def named(rng: random.Random, path: str, title: str) -> str:
    """A page as a caller names it."""
    stem, base = path.removesuffix(".md"), kbdir.managed_join("")
    name = rng.choice((path, path, path, stem, stem, stem.removeprefix(base), path.removeprefix(base), stem.rpartition("/")[2], title, title.lower(),
                       stem.lower(), f"/{stem}", f"{stem}/", "/".join(stem.split("/")[-2:])))
    return rng.choice((name,) * 6 + (f"[[{name}]]", f"[[{name}|shown]]", f"[[{name}#Part]]", f" {name}"))


def a_call(rng: random.Random, pages: dict[str, str], texts: dict[str, str], flavour: hunt.Flavour) -> dict:
    """A question for links or for a scaffold, as an agent may send it."""
    paths = [*pages]
    if rng.random() < 0.4:
        captures = [path for path in paths if "Sources/" in path] or paths
        chosen = [rng.choice(captures if rng.random() < 0.85 else paths) for _ in range(rng.choice((1, 1, 1, 2, 2, 3, 4, 7)))]
        chosen += chosen[:1] if rng.random() < 0.1 else []
        names = [named(rng, path, pages[path]) if rng.random() < 0.5 else path for path in chosen]
        if rng.random() < 0.12:
            names.insert(rng.randint(0, len(names)), rng.choice(("No such talk", "Notes/Nowhere", "Nowhere.md", "a.b c")))
        return {"sources": names} | ({"suggested_title": rng.choice([*pages.values(), "", "Kelp {0}"])} if rng.random() < 0.3 else {})
    args = {"operation": LINKS}
    if rng.random() < 0.4:
        path = rng.choice(paths)
        args["path"] = named(rng, path, pages[path]) if rng.random() < 0.2 else path
    else:
        other = texts[rng.choice(paths)].rpartition("---")[2].split()
        start = rng.randrange(len(other) or 1)
        words = " ".join(other[start:start + rng.choice((1, 2, 4, 9))])
        args["draft_title"] = rng.choice((pages[rng.choice(paths)], pages[rng.choice(paths)], " ".join(rng.sample(hunt.WORDS, 2)), "", rng.choice(hunt.WORDS)))
        if rng.random() < 0.6:
            links = " ".join(hunt.link_to(rng, pages) for _ in range(rng.choice((0, 0, 1, 2, 5))))
            args["draft_body"] = rng.choice((words, words, "", f"`{words}`", f"> {words}", f"| {words} |")) + rng.choice((" ", "\n", "\r\n", "\n\n```\n", "\n~~~\n", " `")) + links
    if rng.random() < 0.5:
        args["limit"] = rng.choice((1, 1, 2, 3, 5, 20, len(pages) * 3 + 1, 400))
    if rng.random() < 0.2:
        args["scope"] = rng.choice(("vault", "vault", "kb"))
    return args


async def generate(side: hunt.Side, client, rng: random.Random, tally: hunt.Tally, until: float, calls: int = 40, ready=None) -> None:
    """Change one vault and ask it, again and again, until the time `until`."""
    flavour = hunt.Flavour(rng)
    layout = "nested" if kbdir.managed_join("") else "root"
    pages: dict[str, str] = {}
    texts: dict[str, str] = {}
    chain: list[str] = []
    while time.monotonic() < until:
        batch: dict[str, str] = {}
        for _ in range(rng.choice((1, 3, 8, 14)) if pages else 14):
            title = rng.choice(flavour.titles)
            name = title if rng.random() < 0.6 else f"{rng.choice(flavour.titles)} {rng.randint(1, 9)}"
            name = "".join(c for c in name if c not in '/:#[]|"\u201c\u201d?*%')[:80].strip(" .") or "Loose"
            # The engine refuses a page `x.md.md`, which has tests of its own below. Here it would cost served calls.
            while name.lower().endswith(".md"):
                name = name[:-3].strip(" .") or "Loose"
            folder = kbdir.managed_join(rng.choice(("Sources/Articles", "Sources/Sessions"))) if rng.random() < 0.45 else rng.choice(hunt.folders(layout))
            batch[rng.choice([*pages]) if pages and rng.random() < 0.3 else f"{folder}/{name}.md"] = title
        known = {**pages, **batch}
        for path, title in batch.items():
            text = captured(rng, flavour, title, known) if "Sources/" in path else hunt.page(rng, title, known, rng.choice((0.0, 0.0, 0.1)), flavour)
            try:
                await side.write({path: text})
            except AssertionError:
                raise
            except Exception as refusal:  # noqa: BLE001 - the store refuses some names and texts; they make no vault
                tally.outcomes[f"write:{type(refusal).__name__}"] += 1
                continue
            pages[path], texts[path] = title, text
        if rng.random() < 0.5:
            # A person takes the words of a Source back, some of them twice.
            words = " ".join(hunt.some(rng, 3, 9, 0, flavour))
            args = {"title": f"Told {rng.randint(1, 99)}", "source_kind": "session", "content": words}
            again = bool(chain) and chain[-1] in pages and rng.random() < 0.7
            try:
                if again:
                    old = await call(client, "read_page", {"page": chain[-1]})
                    args["options"] = {"correction": {"supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "It was shorter."}}
                path = (await call(client, "save_source", args))["path"]
            except (AssertionError, KeyError):
                # The page has another text without an id by now, or another broken page keeps Python from a correction.
                chain.clear()
                tally.outcomes["correction refused"] += 1
            else:
                chain.append(path)
                pages[path], texts[path] = args["title"], f"---\n---\n{words}"
                tally.outcomes["replaced" if "options" in args else "told"] += 1
        for change in ("remove", "move"):
            for path in rng.sample([*pages], min(len(pages) - 1, rng.choice((0, 0, 1, 2)))):
                to = f"{rng.choice(hunt.folders(layout))}/Moved {rng.randint(1, 99)}.md"
                try:
                    await (side.remove(path) if change == "remove" else side.move(path, to))
                except Exception as refusal:  # noqa: BLE001 - as above
                    tally.outcomes[f"{change}:{type(refusal).__name__}"] += 1
                    continue
                title, text = pages.pop(path), texts.pop(path)
                if change == "move":
                    pages[to], texts[to] = title, text
                tally.outcomes[f"{change}d"] += 1
        await settled(side.root, [*pages])
        if ready is not None:
            await ready()
        tally.vaults += 1
        for _ in range(calls):
            args = a_call(rng, pages, texts, flavour)
            kind = "links" if "operation" in args else "note"
            for attempt in range(2):
                outcome, found, oracle = await asyncio.to_thread(asked, side, args)
                if not found:
                    break
                await asyncio.sleep(0.3 * (1 - attempt))
                await settled(side.root, [])
            tally.requests += 1
            tally.outcomes[f"{kind} {outcome}"] += 1
            tally.outcomes[f"{kind} served with pages"] += outcome == "served" and bool(oracle if kind == "links" else (oracle or {}).get("suggested_connections"))
            if found:
                tally.found.append({"args": args, "difference": found, "texts": dict(texts)})


def test_generated_calls_get_pythons_reply(side):
    """Every reply that the engine serves over the generated vaults is Python's, record by record.

    A page whose name ends in `.md.md` stays out: the engine refuses it, as the tests below hold. This run makes one vault, of a seed
    that has both kinds of served calls. A longer search gives `generate` another seed and a later end.
    """
    tally = hunt.Tally()

    async def scenario() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(22), tally, time.monotonic() + 1, calls=100)

    asyncio.run(scenario())
    # A smaller vault is easier to read, so the shortest difference is shown.
    found = min(tally.found, key=lambda each: len(each["difference"]), default=None)
    assert found is None, f"{json.dumps(found['args'], ensure_ascii=False)}\n{found['difference']}\n{list(found['texts'])}"
    for kind in ("links", "note"):
        assert tally.outcomes[f"{kind} served with pages"] >= 10, f"The run compared next to nothing: {dict(tally.outcomes)}"


# --- The repaired differences ---------------------------------------------------------------------------


def at(rel: str) -> str:
    return kbdir.managed_join(rel)


def page(title: str, body: str, kind: str = "insight") -> str:
    return f"---\ntype: {kind}\ntitle: {title}\nupdated: 2025-03-01\n---\n\n{body}\n"


def answered(side: hunt.Side, pages: dict[str, str], args: dict, beside=None) -> tuple[str, str, object]:
    """What `asked` says of one call on a vault of these pages. `beside` changes files next to the store first."""
    async def scenario():
        async with serving() as client:
            await side.begin(client)
            await side.write(pages)
            if beside is not None:
                beside()
                # Python's index of links sees the files as they are now. In a service its file watcher does this.
                find.evict_resolver_caches(side.root)
                assert await asyncio.to_thread(find.await_query_resolver_build, side.root, 60) is not None
            return await asyncio.to_thread(asked, side, args)

    return asyncio.run(scenario())


def twice_named() -> dict[str, str]:
    """Two Sources of which one is called as the other's file name with a second `.md`."""
    return {at("Sources/Sessions/Rope log.md"): page("Rope log", "# Rope log\n\n## Capture\n\nBrass hook on the first coil.", "source"),
            at("Sources/Sessions/Rope log.md.md"): page("Rope beside", "# Rope beside\n\n## Capture\n\nTin hook on the second coil.", "source")}


def test_a_scaffold_on_a_source_with_a_doubled_ending_is_left_to_python(side):
    """A person asks for a note on `Rope log.md.md`. Python writes the scaffold on `Rope log.md`; the engine wrote title,
    excerpt and citation from the other page. The two answers cited different Sources, and neither said so."""
    outcome, found, oracle = answered(side, twice_named(), {"sources": [at("Sources/Sessions/Rope log.md.md")]})
    assert oracle and "first coil" in json.dumps(oracle), "Python stands on the page with one ending"
    assert outcome == "not_served:name_unresolved", f"{outcome}\n{found}"


@pytest.mark.parametrize("asked_for", ["other pages to link", "a scaffold"])
def test_a_name_that_a_file_beside_the_store_shares_is_left_to_python(side, asked_for):
    """A Source and a file of a person's own in `Planning` have one name. Python takes that name for ambiguous: it suggests the
    Source to a page that already links it so, and writes no scaffold on it. The engine took the name for the Source."""
    source, linker = at("Sources/Sessions/Rope log.md"), at("Notes/Insights/Linker.md")
    pages = {source: page("Hook log", "# Hook log\n\n## Capture\n\nBrass hook on the first coil.", "source"),
             linker: page("Rope coil", "# Rope coil\n\nBrass hook [[Rope log]]")}
    links = asked_for != "a scaffold"
    args = {"operation": LINKS, "path": linker} if links else {"sources": ["Rope log", "Linker"]}

    def beside() -> None:
        own = side.root / at("Planning/Rope log.md")
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text(page("Season plan", "# Season plan\n\nOutside words."), encoding="utf-8")

    outcome, found, oracle = answered(side, pages, args, beside)
    told = json.dumps(oracle)
    assert "Hook log" in told if links else "first coil" not in told, "Python takes the name for ambiguous"
    assert outcome == f"not_served:{'page_unported' if links else 'name_unresolved'}", f"{outcome}\n{found}"


def test_a_linked_page_whose_name_ends_in_a_space_is_left_to_python(side):
    """A page links `Rope log ` with a space at its end. Python looks for `Rope log`, finds no page of that name, and suggests
    the linked one as another page to link. The engine left it out."""
    linked, linker = at("Sources/Sessions/Rope log .md"), at("Notes/Insights/Linker.md")
    pages = {linked: page("Hook log", "# Hook log\n\n## Capture\n\nBrass hook on the first coil.", "source"),
             linker: page("Rope coil", "# Rope coil\n\nBrass hook [[Hook log]]")}
    outcome, found, oracle = answered(side, pages, {"operation": LINKS, "path": linker})
    assert oracle, "Python suggests the page"
    assert outcome == "not_served:name_unresolved", f"{outcome}\n{found}"


def test_a_linked_page_with_a_doubled_ending_is_left_to_python(side):
    """A page links `Rope log.md.md`. Python takes the link for `Rope log.md`, leaves that page out and suggests the other. The
    engine left out `Rope log.md.md` and suggested `Rope log.md`: a person saw another page to link."""
    linker = at("Notes/Insights/Linker.md")
    pages = twice_named() | {linker: page("Rope coil", f"# Rope coil\n\nBrass hook [[{at('Sources/Sessions/Rope log.md.md')}]]")}
    outcome, found, oracle = answered(side, pages, {"operation": LINKS, "path": linker})
    assert oracle, "Python suggests a page"
    assert outcome == "not_served:name_unresolved", f"{outcome}\n{found}"


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_a_source_named_by_a_title_that_only_a_decomposed_file_carries_is_kept(side):
    """Two notes share the title `Pineé tag`, and a file of that name lies beside the managed folder, written by a system that
    splits the accent off. Python reads the file and uses it. The engine said that the Source is unavailable and left it
    out, so the scaffold rested on one Source where the person gave two."""
    title = "Pine\u00e9 tag"
    pages = {at("Notes/Insights/Pine card.md"): page(title, "# Card\n\nBrass hook."), at("Notes/Insights/Pine slip.md"): page(title, "# Slip\n\nTin hook."),
             at("Notes/Insights/Linker.md"): page("Rope coil", "# Rope coil\n\nBrass hook.")}

    def beside() -> None:
        (side.root / f"{title}.md".replace("\u00e9", "e\u0301")).write_text(page("Loose pine", "# Loose pine\n\nOutside words."), encoding="utf-8")

    outcome, found, oracle = answered(side, pages, {"sources": [title, "Linker"]}, beside)
    assert "Loose pine" in json.dumps(oracle), "Python finds the file by its composed name"
    assert outcome == "not_served:name_unresolved", f"{outcome}\n{found}"
