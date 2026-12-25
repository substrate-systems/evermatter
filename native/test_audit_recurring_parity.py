"""Compare the engine's audit of subjects, roles and names that recur with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import random
import sys
import unicodedata
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
import yaml  # noqa: E402
from test_audit_dates_parity import EXPERIMENTS, ago, trial  # noqa: E402
from test_audit_outcomes_parity import (  # noqa: E402
    FILES,
    LOG,
    SUMMARY,
    Outcomes,
    key,
    manifest,
    plan,
)
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
    underived,
)
from test_review_parity import LAYOUTS, held_at  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    artifact_role_review,
    artifact_role_state,
    collection_candidate,
    entity_recurrence,
    entity_types,
    indexes,
    init,
    planning,
    read_engine_audit_recurring_state,
    read_engine_client,
    records,
    source_corrections,
    vault,
)
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_review_parity`: held by the module, the shared fixtures isolate its tests with and without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

SUBJECTS = "collection_candidate"
PROMOTION = "artifact_role_promotion"
TRANSIENT = "transient_state_review"
NAMES = "entity_recurrence"


class Recurring(Outcomes):
    """One vault with pages in the folders of compiled notes, and the two answers to an audit of them."""

    def path(self, relative: str) -> str:
        """These folders stand at the root of a vault without the layer above them."""
        area = relative.removeprefix("Notes/")
        if self.managed == LAYOUTS["root"] and area.split("/")[0] in indexes.compiled_area_folders(self.root):
            relative = area
        return super().path(relative)


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    # As in `test_audit_outcomes_parity`.
    for module in (records, planning):
        monkeypatch.setattr(module, "require_store_storage", lambda _manifest: None, raising=False)
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Recurring(root, engine_client, LAYOUTS[request.param])


async def asked(side: Recurring, *categories: str) -> dict:
    """The reply in full, after both details gave Python's text and each page of a finding has a record."""
    reply = await side.asked(*categories)
    served = await asyncio.to_thread(side.ask, {"categories": list(categories)})
    named = {record["path"] for record in served.records}
    for finding in reply["findings"]:
        assert {finding["path"], *finding.get("paths", ())} <= named
    side.recorded = named
    return reply


# --- Subjects that no collection holds -------------------------------------------------------

#: One event of a tool on each of four days, as `tests/test_collection_claims.py` has them.
EVENTS = (("2026-08-01", "Purchased a blade for $120"), ("2026-08-08", "Renewed the blade"),
          ("2026-08-15", "Cancelled the blade"), ("2026-08-22", "Refunded $40"))
BESIDE = "#oak-bench #tin-shed #yew-rack"


def slip(day: str, *units: str, tags: str = "[]", number: int | None = None, more: str = "") -> str:
    """A page of one day with these observations."""
    ident = "" if number is None else f"exomem_id: {key(number)}\n"
    return (f"---\ntype: insight\n{ident}title: Slip\ncreated: {day}\nupdated: 2026-12-01\ntags: {tags}\n{more}---\n\n"
            "## Observations\n\n" + "".join(f"- [purchase] {unit}\n" for unit in units))


def shelf(subject: str = "band-saw", beside: str = BESIDE, events=EVENTS, name: str = "Slip", number: int = 0x50, **more) -> dict[str, str]:
    """A page for each event. The names do not sort as the days do."""
    count = len(events)
    return {f"Notes/Insights/{name} {count - at}.md": slip(day, f"{text} #{subject} {beside} ^event", number=number + at, **more)
            for at, (day, text) in enumerate(events)}


def subjects(reply: dict) -> list[str]:
    return [finding["meta"]["review_partition"] for finding in reply["findings"]]


def test_a_subject_that_recurs_is_found_exactly_as_python_finds_it(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Insights/Plain.md": slip("2026-08-01", "The oak dries")})
            reply = await asked(side, SUBJECTS)
            assert reply["findings"] == [] and "metadata" not in reply
            pages = shelf()
            await side.write(pages)
            reply = await asked(side, SUBJECTS)
            # The four names stand on the same units, so they are one subject.
            assert subjects(reply) == ["band-saw"]
            [finding] = reply["findings"]
            assert finding["meta"]["domain_terms"] == ["band-saw", "oak-bench", "tin-shed", "yew-rack"]
            assert finding["meta"]["strength"] == "moderate" and len(finding["meta"]["evidence_units"]) == 4
            # The first unit is the oldest one, and the finding stands at the first page by name.
            assert finding["meta"]["evidence_units"][0].endswith(f"{key(0x50)}#event")
            assert finding["path"] == side.path("Notes/Insights/Slip 1.md") and len(finding["paths"]) == 3
            # Each page that counted has a record, also the one that no finding names.
            assert side.path("Notes/Insights/Plain.md") in side.recorded
            # More than eight units, more than six names, and enough pages for a strong one.
            many = [(f"2026-07-{at:02d}", text) for at, (_, text) in enumerate(EVENTS * 3, 1)]
            await side.write(shelf("plane", BESIDE + " #zinc #ash #elm #yew", events=[(day, text) for day, text in many], name="Leaf", number=0x90))
            await side.write({"Notes/Insights/Late.md": slip("2026-09-01", "Renewed #plane #ash", tags="[Zinc, 7, ELM]")})
            reply = await asked(side, SUBJECTS)
            assert "band-saw" in subjects(reply) and subjects(reply) == sorted(subjects(reply)) and len(subjects(reply)) > 2
            found = {finding["meta"]["review_partition"]: finding["meta"] for finding in reply["findings"]}
            assert found["ash"]["strength"] == "strong" and len(found["ash"]["evidence_units"]) == 8
            assert len(found["ash"]["domain_terms"]) == 6

    asyncio.run(scenario())
    assert set(side.told) == {"served"} and side.told["served"] == 3


def test_a_subject_that_nearly_recurs_is_not_found(side):
    """One page, one day, one change or one other name too few, a span of a day too few, and each edge itself."""
    three = EVENTS[:3]
    quiet = "A lasting note"
    cases = {
        "edge": (three, BESIDE, True),
        "two pages": (EVENTS[:1] + EVENTS[3:], BESIDE, False),
        "two days": ([EVENTS[0], EVENTS[0], EVENTS[3]], BESIDE, False),
        "thirteen days": ([("2026-08-01", "Paid"), ("2026-08-05", "Paid"), ("2026-08-14", "Paid")], BESIDE, False),
        "two changes": ([*EVENTS[:2], ("2026-08-20", quiet)], BESIDE, False),
        "a change more": ([*EVENTS[:3], ("2026-08-20", quiet)], BESIDE, True),
        "one other name": (three, "#oak-bench", False), "two other names": (three, "#oak-bench #tin", True),
        # The category of each unit is a word of change, which names nothing.
        "no other name": (three, "", False), "common words": (three, "#oak-bench #about #hub #note", False),
    }

    async def scenario():
        async with serving():
            for name, (events, beside, is_found) in cases.items():
                pages = {f"Notes/Insights/Slip {at}.md": slip("2020-01-01", quiet) for at in range(1, 5)}
                await side.write(pages | shelf(events=events, beside=beside))
                assert ("band-saw" in subjects(await asked(side, SUBJECTS))) is is_found, name

            # One page with all units names no subject, however many days they tell of.
            await side.write(pages | {"Notes/Insights/Slip 1.md": slip("2026-08-01", *(f"{text} #band-saw {BESIDE}" for _, text in EVENTS))})
            assert subjects(await asked(side, SUBJECTS)) == []

    asyncio.run(scenario())
    assert side.told == {"served": len(cases) + 1}


#: The text of the third unit, and whether it tells of a change. The classes are Python's: a digit of another script is a
#: digit, an underscore and a letter join a word, a combining accent ends one, and a no-break space is a space.
TEXTS = {
    "Paid": True, "It was paid.": True, "unpaid": False, "paid_off": False, "pre-paid": True, "PAID": True, "paid\u0301": True,
    "\u00e9paid": False, "paid\u00e9": False, "paid7": False, "paid\u0663": False, "\uff50aid": False, "paid\u00a0off": True,
    "expi\u017fed": False, "\u017ftarted": True, "\u017ftopped": True, "started\u200b": True, "\u0130paid": True,
    "on 2026-08-01": True, "on 12026-08-01": False, "on 2026-08-012": False, "on \u0662\u0660\u0662\u0666-08-01": True,
    "on \u06632026-08-01": False, "on 2026-08-01\u0663": False, "x2026-08-01x": True, "2026\u201108\u201101": False,
    "2026-08-01-02": True, "1-2026-08-01": True, "2026-8-01": False, "99-2026-08-01": True,
    "for $5": True, "for $ 5": True, "for $\u00a05": True, "for $\u0665": True, "for $  5": False, "for \u20ac5": True, "\u00a35": True, "\u00a55": False,
    "5 usd": True, "5usd": True, "5 u\u017fd": True, "5 usds": False, "5 usd_": False, "5 usd\u0301": True, "x5 usd": False, "_5 usd": False,
    "\u00e95 eur": False, "5,25 EUR": True, "5.255 GBP": True, "5\u2003gbp": True, "\u0665 gbp": True, "5  gbp": False, "5 gb": False,
    "a.5 eur": True, "\u03015 eur": True, "5 eur\u00e9": False, "5\u00a0eur\u00a0": True,
}


def test_a_text_tells_of_a_change_as_python_reads_it(side):
    assert {text: collection_candidate._state_text(text) for text in TEXTS} == TEXTS
    # The engine reads these two shapes by hand.
    assert collection_candidate._ISO_DATE.pattern == r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
    assert set(collection_candidate._CURRENCY.pattern.split("\\")[1:]) and "(?<" not in collection_candidate._CURRENCY.pattern

    async def scenario():
        async with serving():
            pages, wanted = {}, []
            for at, (text, is_state) in enumerate(TEXTS.items()):
                # Each text is the third change of a subject of its own.
                events = (EVENTS[0], EVENTS[1], ("2026-08-20", text))
                pages |= shelf(f"saw-{at}q", "#oak #tin", events, name=f"Page {at}", number=0x1000 + 8 * at)
                if is_state:
                    wanted.append(f"saw-{at}q")
            await side.write(pages)
            # The names beside them are on a third of the units each, so another two are needed that are not.
            assert subjects(await asked(side, SUBJECTS)) == []
            for path, text in pages.items():
                mark = path.removeprefix("Notes/Insights/Page ").split(" ")[0]
                pages[path] = text.replace("#oak #tin", f"#oak-{mark}q #tin-{mark}q")
            await side.write(pages)
            found = [name for name in subjects(await asked(side, SUBJECTS))]
            assert sorted(f"saw-{name.split('-')[1]}" for name in found) == sorted(wanted)

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_name_compares_in_the_form_that_python_gives_it(side):
    """A tag of a page in another letter case, in the other Unicode form, or with white space. The finding cites only the
    units that write the name as it compares."""
    def tagged(*tags: str) -> dict[str, str]:
        return {f"Notes/Insights/Tag {at}.md": slip(day, text, tags=json.dumps([tag, "oak", "tin"], ensure_ascii=False))
                for at, ((day, text), tag) in enumerate(zip(EVENTS, tags, strict=False))}

    async def scenario():
        async with serving():
            # `Café`, once in the other Unicode form and once in capitals. A wide letter and a no-break space compare too.
            for tags, name in (
                (("caf\u00e9", "CAF\u00c9", "cafe\u0301", "caf\u00e9"), "caf\u00e9"),
                (("band saw", "band\u00a0saw", "band-saw", "Band  Saw"), "band-saw"),
                (("stra\u00dfe", "STRASSE", "Stra\u00dfe", "strasse"), "strasse"),
                (("\uff53\uff41\uff57n", "sawn", "\ufb01", "sawn"), "sawn"),
                (("ǅep", "ǆep", "ǄEP", "džep"), "džep"), (("ash\x1fyew\x1celm", "ash yew elm", "ash-yew-elm", "ash  yew-elm"), "ash-yew-elm"),
            ):
                await side.write(tagged(*tags))
                reply = await asked(side, SUBJECTS)
                assert name in {term for finding in reply["findings"] for term in finding["meta"]["domain_terms"]} or name == "sawn"
            # No unit writes the name as it compares, so Python shows no finding.
            await side.write(tagged(*["band saw"] * 4) | {
                f"Notes/Insights/Tag {at}.md": slip(day, text, tags='["Band Saw", "a b", "c d"]') for at, (day, text) in enumerate(EVENTS)})
            assert subjects(await asked(side, SUBJECTS)) in ([], ["purchase"])
            # A letter that the worker's Unicode does not know as the engine does.
            await side.write(tagged(*["saw\u1acf"] * 4))
            await side.refused({"categories": [SUBJECTS]}, "name_unresolved")

    asyncio.run(scenario())
    assert side.told["served"] == 7


def test_a_word_that_is_everywhere_names_no_subject(side):
    """A share of the units is only told from a hundred of them, and one at the edge is not too much."""
    async def scenario():
        async with serving():
            saws = {f"Notes/Insights/Saw {at}.md": slip(f"2026-08-{at * 4:02d}", "Paid #saw #elm #tin #yew") for at in range(1, 6)}
            rest = {f"Notes/Insights/Rest {at}.md": slip("2026-08-01", *(f"Dry wood {unit}" for unit in range(47))) for at in range(2)}
            await side.write(saws | rest)
            # 5 of 99 units.
            assert subjects(await asked(side, SUBJECTS)) == ["elm"]
            await side.write({"Notes/Insights/More.md": slip("2026-08-01", "Dry wood")})
            # 5 of 100 is the edge itself.
            assert subjects(await asked(side, SUBJECTS)) == ["elm"]
            await side.write({"Notes/Insights/More.md": slip("2026-08-01", "Dry wood #elm")})
            reply = await asked(side, SUBJECTS)
            assert subjects(reply) == ["saw"] and "elm" not in reply["findings"][0]["meta"]["domain_terms"]

    asyncio.run(scenario())
    assert side.told == {"served": 3}


def test_the_pages_that_count_are_those_of_python(side):
    """The folder, the status and the date of a page decide whether its units count."""
    late = EVENTS[2]

    async def scenario():
        async with serving():
            two = shelf(events=EVENTS[:2])
            await side.write(two)
            assert subjects(await asked(side, SUBJECTS)) == []
            unit = f"{late[1]} #band-saw {BESIDE}"
            whole = slip("2026-08-15", unit)
            kept = {
                "Notes/Insights/Third.md": whole, "Notes/Patterns/Third.md": whole, "Notes/Third.md": whole, "Entities/Tools/Third.md": whole,
                "Sources/Third.md": whole, "Evidence/Third.md": whole, "Third.md": whole, "Notes/index.md": whole,
                "Notes/Insights/Old.md": slip("2026-08-15", unit, more="status: archived\n"),
                "Notes/Insights/Odd.md": slip("2026-08-15", unit, more="status: polished\n"),
                "Notes/Insights/Undated.md": slip("2026-08-15", unit).replace("created: 2026-08-15\nupdated: 2026-12-01\n", ""),
                "Notes/Insights/Soon.md": slip("soon", unit), "Notes/Insights/Falls.md": slip("''", unit),
                "Notes/Insights/Zoned.md": slip("2026-08-15T00:30:00-02:00", unit),
                # In UTC this is the day before, which is one too few.
                "Notes/Insights/Early.md": slip("2026-08-15T00:30:00+02:00", unit), "Notes/Insights/Zero.md": slip("0", unit),
                "Notes/Insights/Bare.md": f"- [purchase] {unit}\n",
            }
            empty = "Nothing.\n"
            seen = []
            for path, text in kept.items():
                await side.write({path: text})
                if subjects(await asked(side, SUBJECTS)):
                    seen.append(path)
                await side.write({path: empty})
            assert {"Notes/Insights/Third.md", "Notes/Insights/Odd.md", "Notes/Insights/Falls.md", "Notes/Insights/Zoned.md"} <= set(seen)
            assert not {"Sources/Third.md", "Evidence/Third.md", "Notes/Insights/Old.md", "Notes/Insights/Undated.md", "Notes/Insights/Soon.md", "Notes/Insights/Early.md",
                        "Notes/Insights/Bare.md"} & set(seen)
            # A replaced Source and a page without a line end, an empty one, and one that is only a header.
            await side.write({"Notes/Insights/Third.md": whole.rstrip("\n"), "Notes/Insights/None.md": "", "Notes/Insights/Head.md": "---\ncreated: 2026-08-15\n---",
                              "Notes/Insights/Fenced.md": slip("2026-08-15", "x").replace("- [purchase] x", f"```\n- [purchase] {unit}\n```")})
            [finding] = (await asked(side, SUBJECTS))["findings"]
            assert len(finding["meta"]["evidence_units"]) == 3

    asyncio.run(scenario())
    assert set(side.told) == {"served"}


def test_the_address_of_a_unit_is_that_of_a_plain_reading(side):
    """A name that two units share leads to neither. One without a name has its fingerprint, also as the second of two that
    say the same. A page without an id is named by its path."""
    async def scenario():
        async with serving():
            unit = f"Paid #band-saw {BESIDE}"
            await side.write({
                "Notes/Insights/Tw\u00edn & co #1.md": slip("2026-08-01", unit, unit, f"{unit} ^one", f"Renewed #band-saw {BESIDE} ^one"),
                "Notes/Insights/Block.md": slip("2026-08-10", "x").replace("- [purchase] x", "## Claim\n\n- id: gr\u00fcn-1\n- tags: band-saw, oak-bench\n\nPaid."),
                "Notes/Insights/Zinc.md": slip("2026-08-20", f"{unit} ^zinc", number=3),
            })
            reply = await asked(side, SUBJECTS)
            units = {unit for finding in reply["findings"] for unit in finding["meta"]["evidence_units"]}
            assert any("#unit-" in unit for unit in units) and any(unit.endswith("#zinc") for unit in units)
            assert not any(unit.endswith("#one") for unit in units)

    asyncio.run(scenario())
    assert side.told == {"served": 1}


FIELDS = """    subject: {type: string, required: true}
    day: {type: date, required: true}
    kind: {type: enum, enum: [bench tool, hand tool]}
    tags: {type: array, items: {type: string}}
"""
LOGGED = """    subject: {type: string, required: true}
    day: {type: date, required: true}
    details: {type: array, items: {type: object}}
"""


def claiming(claims: str, title: str = "Bench tools", ident: str = key(0xC1), storage: str = SUMMARY, lifecycle: str = "active") -> str:
    text = manifest(ident, title, "records", "day, subject", LOGGED if storage == LOG else FIELDS, f"claims:\n{claims}" if claims else "", storage)
    text = text.replace("name: tool,", "name: subject,")
    return text.replace("lifecycle: active", f"lifecycle: {lifecycle}")


@pytest.mark.parametrize("storage", [SUMMARY, FILES], ids=["summary", "files"])
def test_what_a_collection_claims_is_no_new_subject(side, storage):
    async def scenario():
        async with serving():
            await side.write(shelf())
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"]
            made = await side.create(claiming("  terms: [band]\n", storage=storage))
            # One word is no claim.
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"]
            rows = [{"subject": f"Slip {at}", "day": f"2026-08-0{at}"} for at in range(1, 4)]
            await side.add(made, {**rows[0], "subject": "Saw"})
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"]
            # Two rows of one value make it a word of the collection.
            await side.add(made, {**rows[1], "subject": "saws"})
            assert subjects(await asked(side, SUBJECTS)) == ["oak-bench"]
            assert made in side.recorded
            await side.add(made, {**rows[2], "tags": ["oak", "bench"], "kind": "bench tool"})
            await side.add(made, {"subject": "Plane", "day": "2026-08-09", "tags": ["oak"], "kind": "bench tool"})
            assert subjects(await asked(side, SUBJECTS)) == []
            if storage == FILES:
                assert len([path for path in side.recorded if path.startswith(side.path("Records/")) and path != made]) == 4

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_only_a_collection_of_records_that_takes_pages_claims(side):
    async def scenario():
        async with serving():
            await side.write(shelf())
            words = "  terms: [band, saw]\n"
            made = await side.create(claiming(words, lifecycle="paused"))
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"] and made in side.recorded
            await side.create(plan())
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"]
            await side.create(claiming("  tags: [saw]\n  match: {type: [insight]}\n", "Saws", key(0xC2)))
            # One word counts where the collection says which pages are its own, and it covers no longer name.
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"]
            await side.create(claiming("  terms: [oak]\n  tags: [bench, note]\n", "Benches", key(0xC3)))
            await side.create(claiming("", "Quiet", key(0xC4)))
            reply = await asked(side, SUBJECTS)
            assert subjects(reply) == ["band-saw"] and "oak-bench" not in reply["findings"][0]["meta"]["domain_terms"]
            await side.create(claiming("  terms: [band]\n  match: {type: [failure]}\n", "Bands", key(0xC5)))
            assert subjects(await asked(side, SUBJECTS)) == []

    asyncio.run(scenario())
    assert set(side.told) == {"served"}


def test_the_projects_of_the_vault_are_no_subjects(side):
    async def scenario():
        async with serving():
            registry = "_Schema/project-keys.yaml"
            await side.write(shelf() | {registry: "projects:\n  Band-Saw: {folder: Saws}\n  zinc: {folder: Zinc}\n"})
            assert subjects(await asked(side, SUBJECTS)) == ["oak-bench"]
            assert side.path(registry) in side.recorded
            # The registry changed after the worker read it.
            other = shelf() | {registry: "projects:\n  oak-bench: {folder: Oak}\n"}
            frame = side.frame([SUBJECTS])
            await side.write(other)
            stale = side.engine.request("audit", {"categories": [SUBJECTS]}, **{**side.frame([SUBJECTS]), "state": frame["state"]})
            assert stale.status != "served"
            assert subjects(await asked(side, SUBJECTS)) == ["band-saw"]
            await side.write({registry: "nothing: 1\n"})
            await side.refused({"categories": [SUBJECTS]}, "registry_skew")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "registry_skew": 1}


def test_what_only_python_reads_leaves_the_subjects_to_python(side, monkeypatch):
    subject = {"categories": [SUBJECTS]}

    async def scenario():
        async with serving():
            await side.write(shelf())
            unit = f"Paid #band-saw {BESIDE}"
            head = "type: insight\ncreated: 2026-08-15"
            for front in (f"{head}\njust words", f"{head}\na: &x 1\nb: *x", f"type:\tinsight\n{head}"):
                await side.write({"Notes/Insights/Odd.md": f"---\n{front}\n---\n\n- [purchase] {unit}\n"})
                await side.refused(subject, "page_unported")
            # A list below an empty line is read.
            await side.write({"Notes/Insights/Odd.md": f"---\n{head}\ntags:\n\n  - oak\n\n  - ash\n---\n\n## Observations\n\n- [purchase] {unit}\n"})
            assert len((await asked(side, SUBJECTS))["findings"][0]["meta"]["evidence_units"]) in (4, 5)
            # A page beside the store has no stored units.
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            late = side.path("Notes/Insights/Late.md")
            writes = [vault.PlannedWrite(path=side.root / late, content=slip("2026-08-28", unit))]
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: vault.batch_atomic_write(writes, vault_root=side.root))
            await side.refused(subject, "derivation_behind")
            assert underived(side.root, late), "the case reads a page that its derivation has not reached"

    asyncio.run(scenario())
    assert side.told == {"served": 1, "page_unported": 3, "derivation_behind": 1}


@pytest.mark.parametrize("kind", ["loose", "link", "no text"])
def test_a_file_that_is_no_page_of_the_store_adds_no_unit(side, monkeypatch, kind):
    """Python too reads the pages of the store alone, and no text from bytes that are none."""
    async def scenario():
        async with serving():
            await side.write(shelf())
            added = slip("2026-08-28", f"Paid #band-saw {BESIDE}")
            other = side.root / side.path("Notes/Insights/Other.md")
            if kind == "no text":
                await side.write({"Notes/Insights/Other.md": added.encode() + b"\xff"})
            else:
                # The service does not take the file in while the test asks.
                monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
                if kind == "loose":
                    other.write_text(added)
                else:
                    other.symlink_to(side.root / side.path("Notes/Insights/Slip 1.md"))
            [finding] = (await asked(side, SUBJECTS))["findings"]
            assert len(finding["meta"]["evidence_units"]) == 4 and side.path("Notes/Insights/Other.md") not in finding["paths"]

    asyncio.run(scenario())
    assert side.told == {"served": 1}


def test_the_checks_answer_beside_those_of_other_groups(side):
    async def scenario():
        async with serving():
            await side.write(shelf() | {"Notes/Over.md": trial(ago(50), "3"), "Notes/Experiments/Glue.md": tried(method() + pending("No safety results yet.", "batch 3", result="Safety results: 2."))})
            await asked(side, PROMOTION, TRANSIENT, SUBJECTS, EXPERIMENTS)
            await side.same({"categories": [TRANSIENT, "broken_wikilink", PROMOTION], "detail": "full"})
            for categories in ([SUBJECTS], [SUBJECTS, EXPERIMENTS], [SUBJECTS, "unreflected_observations"], ["index_drift", SUBJECTS, "name_drift"][:2]):
                reply = await asked(side, *categories)
                assert "band-saw" in [finding.get("meta", {}).get("review_partition") for finding in reply["findings"]]
            for limit in (0, 50):
                await side.same({"categories": [SUBJECTS], "legacy_sample_limit": limit})
            side.seconds = 60.0
            whole = await side.same({"categories": [SUBJECTS, EXPERIMENTS]})
            assert whole["meta"]["coverage"]["complete"] is True

    asyncio.run(scenario())
    assert side.told == {"served": 9}


def test_generated_vaults_give_the_same_subjects(side):
    dice = random.Random(20260814)
    names = ("saw", "band-saw", "Oak", "oak", "tin", "elm", "zinc", "yew", "about", "note", "question", "ash-wood", "stra\u00dfe", "caf\u00e9", "cafe\u0301")
    texts = ("Paid", "Dry", "for $5", "2026-01-01", "It was renewed", "lasting", "expired_", "5 eur")

    async def scenario():
        async with serving():
            found = 0
            for _turn in range(4):
                pages = {}
                for at in range(30):
                    units = [f"{dice.choice(texts)} " + " ".join(f"#{name}" for name in dice.sample(names, dice.randrange(4)))
                             + dice.choice(("", "", f" ^u{unit}")) for unit in range(dice.randrange(1, 6))]
                    tags = json.dumps(dice.sample(names, dice.randrange(3)), ensure_ascii=False)
                    pages[f"Notes/Insights/Leaf {at}.md"] = slip(f"2026-0{dice.randrange(1, 9)}-1{dice.randrange(9)}", *units, tags=tags,
                                                                  number=dice.choice((None, 0x2000 + at)))
                await side.write(pages)
                found += len((await asked(side, SUBJECTS))["findings"])
            assert found > 8, found

    asyncio.run(scenario())
    assert side.told == {"served": 4}


@pytest.mark.parametrize("category", [SUBJECTS, PROMOTION, NAMES])
@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_walk_leaves_the_audit_to_python(side, engine, rule, category):  # noqa: F811
    """As in `test_audit_dates_parity`: the engine is stopped where it lists the receipts, before it reads a page."""
    async def scenario():
        async with serving():
            await side.write(shelf() | {"Notes/Experiments/Glue.md": tried(method())} | telling("See [[Zelkova Press]].", "See [[Zelkova Press]]."))
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "notes.yaml"
            args = {"categories": [category]}
            assert (await side.same(args))["findings"]
            for _ in range(20):
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame, [category])
                with held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", args, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("excluded:\n  - Notes/\n")
                served = await asking
                if during:
                    break
            assert during and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 1


# --- Methods to keep and results that have come ------------------------------------------------


def tried(body: str, *more: str, kind: str = "experiment", title: str = "Trial", status: str = "active") -> str:
    front = "".join(f"{line}\n" for line in more)
    return f"---\ntype: {kind}\nstatus: {status}\ntitle: {title}\n{front}---\n{body}"


def method(context="batch 1", cue="Reusable method: stir twice.", result="Taste results: worked well.") -> str:
    """As in `tests/test_artifact_role_review.py`, which these cases follow."""
    return (f"## Procedure\n- id: method\n- context: {context}\n\n{cue}\n\n"
            f"## Result\n- id: outcome\n- context: {context}\n\n{result}\n")


def pending(text="No taste results yet.", context="batch 1", result_context=None, result="Taste results: measured 2.") -> str:
    return (f"## Claim\n- id: pending\n- context: {context}\n\n{text}\n\n## Result\n- id: result\n"
            f"- context: {context if result_context is None else result_context}\n\n{result}\n")


#: The body of a trial, further lines of its header, and the families that Python finds.
METHODS = {
    "both cues": (method(), (), 1), "no cue": (method(cue="Stir twice."), (), 0), "no success": (method(result="Taste results: measured 2."), (), 0),
    **{f"cue {at}": (method(cue=cue), (), 0) for at, cue in enumerate((
        "If reusable, stir twice.", "Might be reusable.", "Planned reusable method.", "Never reusable.", "> Reusable method: stir twice.",
        "```\nReusable method.\n```", "~~~\nReusable method.\n```\n~~~", "Nonreusable method.", "Reusable_ method.", "reusable\u0663", "\u00e9reusable", "reusable\u0301",
        'Say "reusable" here.', "Say \u201creusable\u201d here.", "Say `reusable` here.", "x\n  > reusable"))},
    **{f"cue that counts {at}": (method(cue=cue), (), 1) for at, cue in enumerate((
        "REUSABLE.", "\uff32eusable method.", "Not so. Reusable method.", "reusable\u20dd", "Use  this\u00a0method.", 'Say "reusable here.', "Say \u201dreusable\u201c here.",
        "```\nx\n```\nReusable method.", "reusable-method", 'A "x" reusable "y" one.'))},
    **{f"result {at}": (method(result=result), (), 0) for at, result in enumerate((
        "Not a successful outcome.", "Failed; worked well elsewhere.", "If it succeeded.", "> It worked well."))},
    "no context": (method(context=""), (), 0), "future context": (method(context="future batch"), (), 0),
    "earlier context": (method(context="earlier batch"), (), 0), "a word more": (method(context="earlierish batch"), (), 1),
    "two methods": (method() + "\n## Procedure\n- id: other\n- context: batch 1\n\nReusable: cool first.\n", (), 0),
    "two contexts": (method() + method("batch 2").replace("id: method", "id: second").replace("id: outcome", "id: second-outcome"), (), 2),
    "same context": (method("BATCH  1").replace("BATCH  1", "batch 1", 1), (), 1), "said twice": (method() + method(), (), 1),
    "one name twice": (method() + "\n## Claim\n- id: method\n\nA second one.\n", (), 1),
    "linked": (method("batch 1").replace("- context: batch 1\n\nTaste", "- relations: supports: [[#method]]\n\nTaste"), (), 1),
    "linked in its text": (method().replace("- context: batch 1\n\nTaste results:", "\nTaste [[#^method|one]] results:"), (), 1),
    "by its category": (method().replace("## Procedure\n", "## Claim\n- category: technique\n").replace("## Result\n", "## Claim\n- category: result\n"), (), 1),
    "by its second category": (method().replace("## Procedure\n", "## Claim\n- category: fact, procedure\n"), (), 1),
    "in one line": ("- [procedure] Reusable method: stir (batch 1) ^method\n- [result] It succeeded (batch 1) ^outcome\n", (), 1),
    "without names": ("- [procedure] Reusable method: stir (batch 1)\n- [result] It succeeded (batch 1)\n", (), 1),
    "with an identity": (method(), (f"exomem_id: {key(0x700)}",), 1), "with a verdict": (method().replace("- id: outcome\n", "- id: outcome\n- verdict: supported\n"), (), 1),
    "broad": (method(), ("tags: [Oak, '#Hub ']",), 0), "tags in a text": (method(), ("tags: hub",), 1), "number tags": (method(), ("tags: [7, null, 2026-01-01]",), 1),
}

PENDING = {
    "both": (pending(), (), 1), "no context": (pending(context=""), (), 1), "awaiting": (pending(text="Awaiting taste results."), (), 1),
    "no subject": (pending(text="No results yet."), (), 1), "are available": (pending(text="No taste conclusions are available yet!"), (), 1),
    "accented": (pending(text="No caf\u00e9 results yet.", result="Cafe\u0301 results: measured 2."), (), 1),
    "long subject": (pending(text="No one two three four results yet.", result="One two three four results: 2."), (), 1),
    "too long": (pending(text="No one two three four five results yet.", result="One two three four five results: 2."), (), 0),
    "titled": (pending(text="No taste results yet.", result="Measured 2.").replace("## Result\n", "## Result: Taste\n"), (), None),
    "with the mark": (pending(text="No results yet.", result="Results : 2."), (), 1),
    **{f"text {at}": (pending(text=text), (), 0) for at, text in enumerate((
        "Previously no taste results yet.", "At that time no taste results yet.", "Before, no taste results yet.", "> No taste results yet.",
        "```\nNo taste results yet.\n```", "If no taste results yet.", "Will be awaiting taste results.", "No safety results yet.",
        "Awaiting the taste results.", "No taste measurement yet.", "No  taste, results yet."))},
    **{f"context {at}": (pending(context=context), (), 0) for at, context in enumerate((
        "previously, batch 1", "at that time batch 1", "before batch 1", "planned batch 1", "if batch 1", "future trial 1"))},
    "another batch": (pending(result_context="batch 2"), (), 0), "two of them": (pending(context=""), ("n: 2",), 0),
    "one of them": (pending(context=""), ("n: 1",), 1), "one as a text": (pending(context=""), ("n: '1'",), 1), "one as true": (pending(context=""), ("n: true",), 1),
    "one as a float": (pending(context=""), ("n: 1.0",), 1), "a day": (pending(context=""), ("n: 2026-01-01",), 0), "null": (pending(context=""), ("n: null",), 1),
    "another trial": (pending(context="", result="Taste results: batch 2 measured 2.") + "\n## Claim\nTrial 3 is planned.\n", (), 0),
    "one trial": (pending(context="", result="Taste results: batch 2 measured 2."), (), 1),
    "trials in other scripts": (pending(context="", result="Taste results: batch \u00e9 measured, batch \u00e8 too."), (), 0),
    "one trial in another script": (pending(context="", result="Taste results: batch \u00e9 measured, batch E\u0301 too."), (), 1),
    "qualified": (pending(text="No results yet.") + "\n## Claim\n- context: batch 1\n\nNo safety results yet.\n", (), 0),
    **{f"label {at}": (pending(context="", result=f"Taste results: {label} measured 2."), (), 0) for at, label in enumerate(("trial A/B", "trial #A", "batch @2"))},
    "alone": ("## Result\n- id: only\n\nNo results yet.\n", (), 0), "both wait": (pending(text="No results yet.", result="No results yet."), (), 0),
    "a label that waits": (pending(result="Taste results: no results yet."), (), 0),
    "newer pending": (pending(context="batch 1 2026-09-12", result_context="batch 1 2026-09-01"), (), 0),
    "older pending": (pending(context="batch 1 2026-09-01", result_context="batch 1 2026-09-12"), (), 0),
    "replaced": (pending() + "\n## Claim\n- id: corrected\n- relations: supersedes: [[#pending]]\n\nMore.\n", (), 0),
    "replaces nothing": (pending() + "\n## Claim\n- id: corrected\n- relations: supersedes: [[#missing]]\n\nMore.\n", (), 1),
    "linked newer pending": (pending(context="batch 1 2026-09-12", result_context="batch 1 2026-09-01").replace(
        "- id: pending\n", "- id: pending\n- relations: related: [[#result]]\n"), (), 0),
    **{f"linked and dated {at}": (pending(context=f"batch 1 {first}", result_context=f"batch 1 {second}").replace(
        "- id: pending\n", "- id: pending\n- relations: related: [[#result]]\n"), (), found) for at, (first, second, found) in enumerate((
            ("2026-01-01", "2026-01-02", 1), ("2026-01-01", "2026-01-01", 1), ("2026-01-02", "2026-01-01", 0), ("2026-02-30", "2026-01-01", 1),
            ("0000-01-01", "2026-01-01", 1), ("2026-01-01 2026-01-02", "2025-01-01", 1), ("\u0662\u0660\u0662\u0666-01-02", "2026-01-01", 1),
            ("2026-01-02x", "2026-01-01", 1), ("(2026-01-02)", "2026-01-01", 0)))},
}


def by_page(reply: dict) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for finding in reply["findings"]:
        found.setdefault(finding["path"].rsplit("/", 1)[-1].removesuffix(".md"), []).append(finding)
    return found


def test_the_words_of_a_review_are_those_of_python():
    """What `artifact_role_review` writes inside its functions, which the state repeats."""
    source, said = inspect.getsource(artifact_role_review), read_engine_audit_recurring_state.ROLE_WORDS
    for name, count in (("result_title", 1), ("episode_label", 1), ("label", 1)):
        assert source.count(f'r"{said[name]}"') == count, name
    for name in ("procedures", "outcomes", "syntheses"):
        assert source.count("_filed_under(unit, {" + ", ".join(f'"{word}"' for word in said[name]) + "})") == 1, name
    assert source.count('(EXCLUSIONS | {"future"})') == 1 and said["ahead"] == ["future"]
    assert source.count(r'''r"\b\d{4}-\d{2}-\d{2}\b"''') == 1 and "[.!?\\n]+" in source
    assert artifact_role_state._WIKILINK.pattern == r"\[\[([^\]]+)\]\]"
    assert 'destination["type"] != "research-note"' in inspect.getsource(artifact_role_state)


@pytest.mark.parametrize("family", [PROMOTION, TRANSIENT])
def test_a_trial_is_reviewed_exactly_as_python_reviews_it(side, family):
    cases = METHODS if family == PROMOTION else PENDING

    async def scenario():
        async with serving():
            await side.write({"Notes/Insights/Plain.md": tried(method() + pending(), kind="insight")})
            reply = await asked(side, family)
            assert reply["findings"] == [] and reply["meta"]["coverage"] == {family: "complete"}
            await side.write({f"Notes/Experiments/{name}.md": tried(body, *more) for name, (body, more, _) in cases.items()})
            reply = await asked(side, family)
            found = {name: len(findings) for name, findings in by_page(reply).items()}
            wanted = {name: count for name, (_, _, count) in cases.items() if count}
            assert {name: count for name, count in found.items() if cases[name][2] is not None} == wanted
            assert reply["meta"]["coverage"] == {family: "complete"}
            # The other family of the same pass, and both.
            both = await asked(side, PROMOTION, TRANSIENT)
            assert both["meta"]["coverage"] == {PROMOTION: "complete", TRANSIENT: "complete"}
            assert len(both["findings"]) >= len(reply["findings"])

    asyncio.run(scenario())
    assert side.told == {"served": 3}


def test_another_page_that_holds_the_method_settles_it(side):
    origin = "Notes/Experiments/Glue.md"

    def extracted(text="Reusable method: stir twice.", *relations: str) -> str:
        named = side.path(origin)
        relations = relations or (f"derived_from: [[{named}#method]]", f"supports: [[{named}#outcome]]")
        return "## Procedure\n- id: extracted\n" + "".join(f"- relations: {relation}\n" for relation in relations) + f"\n{text}\n"

    ident = f"exomem_id: {key(0x710)}"
    cases = {
        "as it is": (tried(extracted(), kind="pattern"), True), "other words": (tried(extracted("Reusable method: stir THREE times."), kind="pattern"), False),
        "no link": (tried(extracted(relations := "Reusable method: stir twice.", "related: [[Nowhere]]"), kind="pattern"), False),
        "a trial": (tried(extracted()), False), "an unknown type": (tried(extracted(), kind="bench"), False), "a source": (tried(extracted(), kind="source"), False),
        "one link": (tried(extracted(relations, f"supports: [[{side.path(origin)}#outcome]]"), kind="pattern"), False),
        "by the stem": (tried(extracted(relations, "a: [[Glue#method]]", "b: [[Glue#^outcome]]"), kind="pattern"), True),
        "by the title": (tried(extracted(relations, "a: [[GLUE trial#method]]", "b: [[glue Trial|x#outcome]]", "c: [[Glue Trial#outcome|x]]"), kind="pattern"), True),
        "by the file": (tried(extracted(relations, "a: [[Glue.md#method]]", "b: /Glue.md#outcome"), kind="pattern"), True),
        "by the reference": (tried(extracted(relations, f"a: [[evermatter://memory/{key(0x710)}#method]]", "b: [[Glue#outcome]]"), kind="pattern"), True),
        "in the text": (tried("## Procedure\n- id: extracted\n\nReusable method: stir twice.\n\n```\n[[Glue#method]] [[Glue#outcome]]\n```\n", kind="pattern"), False),
        "archived": (tried(extracted(), kind="pattern", status="archived"), False), "polished": (tried(extracted(), kind="pattern", status="polished"), True),
        "a hub": (tried(extracted(), "tags: [hub]", kind="pattern"), False),
    }
    # A link in the text is a part of the text that both pages must have.
    linked = "Reusable method: stir twice.\n\n```\n[[Glue#method]] [[[Glue#outcome]] [[]] [[a] [[\n```"

    async def scenario():
        async with serving():
            await side.write({origin: tried(method(), ident, title="Glue Trial")})
            assert len((await asked(side, PROMOTION))["findings"]) == 1
            for name, (text, is_settled) in cases.items():
                await side.write({"Notes/Patterns/Kept.md": text})
                reply = await asked(side, PROMOTION)
                assert (not reply["findings"]) is is_settled, name
                # The page decided the finding, also where it settled it.
                assert side.path("Notes/Patterns/Kept.md") in side.recorded or name in ("no link",), name
            await side.write({origin: tried(method(cue=linked), title="Glue Trial"),
                              "Notes/Patterns/Kept.md": tried(f"## Procedure\n- id: extracted\n\n{linked}\n", kind="pattern")})
            assert len((await asked(side, PROMOTION))["findings"]) == 1
            # The page itself, at a place where no page is a compiled one, and a second page of that name.
            for path in ("Notes/Patterns/index.md", "Notes/Patterns/Oak-hub.md", "Sources/Kept.md"):
                await side.write({path: tried(extracted(), kind="pattern")})
                await asked(side, PROMOTION)
            await side.write({"Notes/Insights/Glue.md": tried("Another.\n", kind="insight"), "Notes/Patterns/Kept.md": cases["by the stem"][0]})
            assert len((await asked(side, PROMOTION))["findings"]) == 1

    asyncio.run(scenario())
    assert set(side.told) == {"served"} and side.told["served"] == len(cases) + 6


def test_what_two_sources_say_together_is_found(side):
    """Sources by their names and titles, one that two pages could be, and one that is named twice."""
    def together(*named: str, cue: str = "Taken together, both sources support cooling.") -> str:
        return "## Finding\n- id: synthesis\n" + "".join(f"- relations: derived_from: [[{name}]]\n" for name in named) + f"\n{cue}\n"

    text = "Taken together, both sources support cooling."
    cases = {
        "two": (together("ash", "zinc"), 1), "one": (together("ash"), 0), "one twice": (together("ash", "Sources/ash", "ash.md", "ASH LEAF"), 0),
        "no cue": (together("ash", "zinc", cue="A list of two sources."), 0), "by title": (together("Ash Leaf", "zinc leaf"), 1),
        "of two pages": (together("ash", "twin"), 0), "no source": (together("ash", "Plain"), 0), "wide": (together("ash", "\uff5ainc"), 0),
        "composed": (together("ash", unicodedata.normalize("NFC", "caf\u00e9")), 1), "decomposed": (together("ash", unicodedata.normalize("NFD", "caf\u00e9")), 0),
        "folded": (together("ash", "STRASSE"), 1), "parts": (together("ash#leaf", "zinc"), 0), "a part": (together("ash#^leaf", "ash#leaf", "zinc"), 0),
        "in one line": ("- [finding] Across the studies [[ash]] and [[zinc|it]] agree ^synthesis\n", 1),
        "in its text": (f"## Synthesis\n\n{text} [[ash]] [[zinc]]\n", None),
    }
    sources = {
        "Sources/ash.md": tried("Leaf.\n", kind="source", title="Ash Leaf"), "Sources/zinc.md": tried("Leaf.\n", kind="source", title="Zinc leaf"),
        "Sources/one/twin.md": tried("Leaf.\n", kind="source", title="Twin one"), "Sources/two/twin.md": tried("Leaf.\n", kind="source", title="Twin two"),
        "Sources/caf\u00e9.md": tried("Leaf.\n", kind="source", title="Cup"), "Sources/road.md": tried("Leaf.\n", kind="source", title="Stra\u00dfe"),
        "Notes/Insights/Plain.md": tried("Leaf.\n", kind="insight", title="Plain"),
    }

    async def scenario():
        async with serving():
            await side.write(sources | {f"Notes/Experiments/{name}.md": tried(body, title=f"T {name}") for name, (body, _) in cases.items()})
            found = {name: len(findings) for name, findings in by_page(await asked(side, PROMOTION)).items()}
            assert {name: count for name, count in found.items() if cases[name][1] is not None} == {
                name: count for name, (_, count) in cases.items() if count}
            assert side.path("Sources/ash.md") in side.recorded
            # A research note with the same words and both sources settles one, another page does not.
            copied = together("two#synthesis", "ash", "zinc").replace("id: synthesis", "id: copied")
            for kind, more, is_settled in (("insight", "", False), ("research-note", "", True), ("research-note", "zinc", False)):
                body = copied.replace("- relations: derived_from: [[zinc]]\n", "") if more else copied
                await side.write({"Notes/Research/Kept.md": tried(body, kind=kind, title="Kept")})
                assert ("two" not in by_page(await asked(side, PROMOTION))) is is_settled, (kind, more)

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_a_trial_beyond_the_bounds_is_capped(side):
    """Each bound at its edge and one beyond it, and more findings of one page than Python shows."""
    def crowd(count: int) -> str:
        return "".join(f"- [fact] Leaf {at}\n" for at in range(count))

    def linked(count: int) -> str:
        return "".join(f"- [fact] Leaf {part} " + " ".join(f"[[x{at}]]" for at in range(part, count, 40)) + "\n" for part in range(40))

    def many(count: int) -> str:
        return "".join(method(f"batch {at}").replace("id: method", f"id: m{at}").replace("id: outcome", f"id: o{at}") for at in range(count))

    text = "Taste results: worked well. "
    longest = 8192 - len("batch 1") - len(text)
    cases = {
        "units": (method() + "\n## Observations\n\n" + crowd(398), 1, "complete"), "more units": (method() + "\n## Observations\n\n" + crowd(399), 0, "capped"),
        "text": (method(result=text + "\u00e9" * longest), 1, "complete"), "more text": (method(result=text + "x" * (longest + 1)), 0, "capped"),
        "links": (method() + "\n## Observations\n\n" + linked(3200), 1, "complete"), "more links": (method() + "\n## Observations\n\n" + linked(3201), 0, "capped"),
        "findings": (many(8), 8, "complete"), "more findings": (many(9), 8, "capped"),
        "more units of no trial": (tried(crowd(401), kind="insight"), 0, "complete"), "more units of an old one": (tried(crowd(401), status="archived"), 0, "capped"),
    }

    async def scenario():
        async with serving():
            for name, (body, count, coverage) in cases.items():
                await side.write({"Notes/Experiments/Glue.md": body if body.startswith("---") else tried(body)})
                reply = await asked(side, PROMOTION, TRANSIENT)
                assert (len(reply["findings"]), reply["meta"]["coverage"][PROMOTION]) == (count, coverage), name
                transient = "complete" if name == "more findings" else coverage
                assert reply["meta"]["coverage"][TRANSIENT] == transient, name
            side.seconds = 60.0
            whole = await side.same({"categories": [PROMOTION, TRANSIENT, SUBJECTS]})
            assert whole["meta"]["coverage"]["complete"] is False

    asyncio.run(scenario())
    assert side.told == {"served": len(cases) + 1}


def test_what_only_python_reads_leaves_the_roles_to_python(side, monkeypatch):
    roles = {"categories": [PROMOTION]}

    async def scenario():
        async with serving():
            await side.write({"Notes/Experiments/Glue.md": tried(method())})
            for text, reason in (
                (tried(pending(), "n: [1]"), "page_unported"), (tried(method(cue="Reusable \u1acf")), "page_unported"),
                (tried(method(), "a: &x 1", "b: *x"), "page_unported"), (tried(method(), "just words"), "page_unported"),
                (tried(method(), title="Oak \u1acf"), "name_unresolved"), (tried(method(), status="[active]"), "page_unported"),
                # The line ends that `str.splitlines` has beside the usual ones.
                (tried(method(cue="Reusable\u2028not so")), "page_unported"), (tried(method(cue="x\x0b> y")), "page_unported"),
            ):
                await side.write({"Notes/Experiments/Odd.md": text})
                await side.refused(roles, reason)
            await side.write({"Notes/Experiments/Odd.md": "", "Notes/Insights/Head.md": "---\ntype: experiment\n---", "Notes/Insights/No end.md": tried(method())[:-1]})
            assert len((await asked(side, PROMOTION))["findings"]) == 2
            # A page that waits for its index counts when its text has no unit, and only then can the engine tell its units.
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            for name, body in (("Late", "## Bench\n\nOak [[Glue]].\n"), ("Later", method())):
                late = side.root / side.path(f"Notes/Experiments/{name}.md")
                writes = [vault.PlannedWrite(path=late, content=tried(body))]
                await asyncio.to_thread(store_media.on_store_thread, side.root, lambda writes=writes: vault.batch_atomic_write(writes, vault_root=side.root))
                if name == "Late":
                    assert underived(side.root, side.path("Notes/Experiments/Late.md")), "the case reads a page that waits"
                    assert len((await asked(side, PROMOTION))["findings"]) == 2
            await side.refused(roles, "derivation_behind")

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_file_beside_the_store_is_a_page_that_links_can_mean(side):
    """The files in the folder of a collection. One with a unit leaves the call to Python."""
    async def scenario():
        async with serving():
            body = "## Finding\n- id: synthesis\n- relations: a: [[ash]], b: [[zinc]]\n\nTaken together, they agree.\n"
            await side.write({"Sources/ash.md": tried("Leaf.\n", kind="source"), "Sources/zinc.md": tried("Leaf.\n", kind="source"),
                              "Notes/Experiments/Glue.md": tried(body)})
            assert len((await asked(side, PROMOTION))["findings"]) == 1
            [layer] = [layer for layer in ("Records",)]
            beside = side.root / side.managed / layer / "zinc.md"
            beside.parent.mkdir(parents=True, exist_ok=True)
            beside.write_text("Another leaf.\n")
            assert (await asked(side, PROMOTION))["findings"] == []
            beside.write_text(tried(method()))
            await side.refused({"categories": [PROMOTION]}, "derivation_behind")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "derivation_behind": 1}


def test_generated_trials_are_reviewed_alike(side):
    dice = random.Random(20260917)
    cues = ("Reusable method: stir.", "Use this procedure!", "Not reusable.", "It worked well.", "Taste results: succeeded.", "No taste results yet.",
            "No results yet.", "Awaiting safety conclusions.", "Results: 2.", "Safety conclusions: batch 2 held.", "Taken together, both sources agree.")
    contexts = ("", "batch 1", "batch 1", "Batch  1", "batch 2", "batch 1 2026-01-01", "batch 1 2026-01-02", "earlier")
    fitting = {"Procedure": cues[:3], "Result": cues[3:], "Claim": cues[5:8], "Finding": cues[-1:]}

    def unit(name: str, others: list[str]) -> str:
        rows = [f"- id: {name}"] if dice.random() < 0.8 else []
        rows += [f"- context: {dice.choice(contexts)}"] if dice.random() < 0.8 else []
        rows += [f"- relations: {dice.choice(('supports', 'related', 'supersedes'))}: [[{dice.choice(others)}]]" for _ in range(dice.randrange(3))]
        head = dice.choice(list(fitting))
        return "\n".join([f"## {head}", *rows, "", dice.choice(cues if dice.random() < 0.2 else fitting[head]), ""])

    async def scenario():
        async with serving():
            found = 0
            for _turn in range(5):
                names = [f"Leaf {at}" for at in range(24)]
                others = ["ash", "zinc", "#u0", "#u7", "#u8", "#u9", "#method", *(f"{name}#u{at}" for name in names[:8] for at in (0, 1, 7, 8, 9))]
                pages = {f"Sources/{name}.md": tried("Leaf.\n", kind="source", title=name) for name in ("ash", "zinc")}
                for name in names:
                    kind = dice.choice(("experiment", "experiment", "experiment", "pattern", "research-note"))
                    body = "\n".join(unit(f"u{dice.randrange(6)}" if dice.random() < 0.2 else f"u{at}", others) for at in range(dice.randrange(4)))
                    whole = dice.choice((method, pending))(context=dice.choice(contexts))
                    body = whole.replace("- id: result", "- id: u8").replace("- id: outcome", "- id: u9").replace("- id: pending", "- id: u7") + "\n" + body
                    pages[f"Notes/Experiments/{name}.md"] = tried(body, kind=kind, title=name, status=dice.choice(("active", "active", "active", "archived")))
                await side.write(pages)
                found += len((await asked(side, PROMOTION, TRANSIENT))["findings"])
            assert found > 20, found

    asyncio.run(scenario())
    assert side.told == {"served": 5}


# --- Names that no page has --------------------------------------------------------------------


def note(body: str, *more: str, title: str | None = None, status: str = "active") -> str:
    head = [] if title is None else [f"title: {title}"]
    return "\n".join(["---", "type: insight", *head, f"status: {status}", *more, "---", "", body, ""])


def telling(*bodies: str, name: str = "Leaf", **sources: str) -> dict[str, str]:
    """A page for each text. The names do not sort as they are given."""
    count = len(bodies)
    return {f"Notes/Insights/{name} {count - at:02d}.md": note(body, *([f"sources: ['[[{sources[f's{at}']}]]']"] if f"s{at}" in sources else []))
            for at, body in enumerate(bodies)}


def entity(title: str, *aliases: str, kind: str = "organization", folder: str = "Organizations", file: str | None = None,
           body: str = "Oak.", status: str = "active", page: str = "entity") -> dict[str, str]:
    head = [f"type: {page}", f"title: {title}", f"entity_type: {kind}", f"status: {status}"]
    head += [f"aliases: {json.dumps(aliases, ensure_ascii=False)}"] if aliases else []
    return {f"Entities/{folder}/{file or title}.md": "\n".join(["---", *head, "---", "", body, ""])}


#: Three frames that say what a name is, each a facet of its own.
TOLD = ("{} is an organization.", "organization: {}.", "Membership: {}.")


def told(name: str) -> list[str]:
    return [frame.format(name) for frame in TOLD]


async def names(side: Recurring) -> dict[str, dict]:
    """What both ways of Python and the engine say of each name: from the store that this check keeps alone, and from a
    sweep of all pages, which every other category asks for."""
    alone = await asked(side, NAMES)
    beside = await asked(side, EXPERIMENTS, NAMES)
    assert alone["findings"] == [finding for finding in beside["findings"] if finding["category"] == NAMES]
    found = {}
    for finding in alone["findings"]:
        meta = finding["meta"]
        assert finding["path"] == meta["pages"][0] and meta["identity"] not in found
        assert set(meta["pages"]) | {entry["path"] for entry in meta["near_matches"] + meta["resolution_candidates"]} <= side.recorded
        found[meta["identity"]] = meta
    return found


def test_the_words_of_a_name_are_those_of_python():
    """The state writes out what these functions hold as literals."""
    words = read_engine_audit_recurring_state.NAME_WORDS
    source = inspect.getsource(entity_recurrence)
    assert "(?:(?:a|an|the)\\s+)?" in source and words["articles"] == ["a", "an", "the"]
    assert "(i|we" in source or "i|we" in source
    assert words["speakers"] == ["i", "we"]
    origin = inspect.getsource(entity_recurrence._origin_ref)
    assert [key for key in words["sessions"] if f'"{key}"' in origin] == words["sessions"]
    assert origin.count("_ref\"") == sum(key.endswith("_ref") for key in words["sessions"])
    from evermatter import audit, source_closure
    finding = inspect.getsource(audit._entity_recurrence_finding)
    assert "(" + ", ".join(f'"{start}"' for start in words["memberships"]) + ")" in finding
    assert f"resolved_entries[:{words['most_resolutions']}]" in finding
    assert f'.casefold() != "{words["active"]}"' in inspect.getsource(entity_recurrence.registry_from_facts)
    closed = inspect.getsource(source_closure._eligible_path)
    assert all(f'startswith("{folder}")' in closed for folder in words["captures"]) and closed.count("startswith") == 2


def test_a_name_that_pages_link_is_found_exactly_as_python_finds_it(side):
    async def scenario():
        async with serving():
            await side.write(telling("The oak dries.", "See [[Leaf 01]].") | entity("Tin Works"))
            assert await names(side) == {}
            await side.write(telling("Bought at [[Zelkova Press]].", "[[Zelkova Press]] and [[Zelkova Press]].", "[[Aspen Yard]]", "Oak."))
            found = await names(side)
            assert list(found) == ["zelkova press"]
            assert found["zelkova press"]["reasons"] == [entity_recurrence.REASON_UNRESOLVED_IDENTITY_RECURS]
            assert found["zelkova press"]["page_count"] == 2 and found["zelkova press"]["near_matches"] == []
            # One page that links the name five times is one page, and plain text counts nothing.
            await side.write(telling(" ".join(["[[Zelkova Press]]"] * 5), "Zelkova Press.", "At Zelkova Press.", "The Zelkova Press."))
            assert await names(side) == {}
            # Three names that share a word are told, those with two words first, and the rest is counted.
            await side.write(telling("See [[Zelkova Press Yard]].", "[[Zelkova Press Yard]]", "Oak.", "Tin.")
                             | entity("Zelkova Press", file="z") | entity("Zelkova Mill", file="a") | entity("Aspen Yard", file="b") | entity("Yard Hall", file="c"))
            near = (await names(side))["zelkova press yard"]
            assert [entry["title"] for entry in near["near_matches"]] == ["Zelkova Press", "Zelkova Mill", "Aspen Yard"]
            assert near["near_match_count"] == 4 and near["near_matches_truncated"] == 1

    asyncio.run(scenario())
    assert side.told["served"] == 8


def test_what_a_link_names_is_what_python_reads(side):
    """Each case is linked from two pages, in two ways that name one thing or that name nothing."""
    cases = {
        "alder": ("[[Alder|the shop]]", "[[Alder#history]]"), "birch": ("[[Birch.md]]", "[[ Birch ]]"),
        "cedar": (f"[[{side.path('Notes/Insights/Cedar')}]]", "[[Cedar]]"), "product 2.0": ("[[Product 2.0]]", "[[Product 2.0|it]]"),
        "u.s. mill": ("[[U.S. Mill]]", "[[U.S. Mill#top]]"), "tidal / works": ("[[Tidal / Works]]", "[[Tidal / Works|w]]"),
        "elm hall": ("[[ELM hall]]", "[[Elm  Hall]]"), "strasse": ("[[Stra\u00dfe]]", "[[STRASSE]]"), "fir": ("[[\ufb01r]]", "[[Fir]]"),
        "caf\u00e9": ("[[Caf\u00e9]]", "[[cafe\u0301]]"), "i\u0307ris": ("[[\u0130ris]]", "[[\u0130RIS]]"), "zeta": ("[[\uff3a\uff45\uff54\uff41]]", "[[Zeta]]"),
        "scan.pdf": ("[[scan.pdf]]", "[[Scan.PDF]]"), "gum/leaf": ("[[gum/leaf]]", "[[Gum/Leaf]]"), "hidden": ("[[Hidden|]]", "[[Hidden]]"),
        "wells": ("[[Organizations/Wells]]", "[[Wells]]"),
    }
    quiet = {
        "code": ("`[[Quince]]`", "```\n[[Quince]]\n```"), "folder": ("[[Notes/Patterns/]]", "[[Notes/Patterns/]]"), "empty": ("[[#top]]", "[[|x]]"),
        "marked": ("[[Rowan\nOak]]", "[[Rowan\nOak]]"),
    }

    async def scenario():
        async with serving():
            pages = {}
            for at, (left, right) in enumerate([*cases.values(), *quiet.values()]):
                pages |= telling(f"See {left} here.", f"And {right}.", name=f"Page {at:02d}")
            await side.write(pages)
            found = await names(side)
            assert {name for name in cases if name not in found} == set(), found.keys()
            assert set(found) == set(cases), set(found) - set(cases)
            assert found["alder"]["candidate"] == "Alder" and found["cedar"]["candidate"] == "Cedar"

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_only_a_name_that_nothing_has_is_open(side):
    """A page, two pages, a file and an entity each settle a name, and an entity only when it counts as one."""
    name = "Zelkova Press"
    pages = telling(f"See [[{name}]].", f"With [[{side.path('Notes/Insights/' + name)}]].")
    odd = {
        "superseded": entity("Mill", name, status="superseded"), "no entity": entity("Mill", name, page="insight"),
        "no kind": entity("Mill", name, kind="spaceship"), "no folder": entity("Mill", name, folder="Vessels"),
        "the index": entity("Mill", name, file="index"), "deeper": entity("Mill", name, folder="Organizations/Old"),
    }
    settled = {
        "an alias": entity("Mill", name), "an alias in capitals": entity("Mill", name.upper()), "the folder of the kind": entity("Mill", name, kind="Organizations"),
        "a page": {f"Notes/Patterns/{name}.md": note("Oak.")}, "a title": {"Notes/Patterns/z.md": note("Oak.", title=name)},
        "two pages": {f"Notes/Patterns/{name}.md": note("Oak."), f"Notes/Insights/{name}.md": note("Tin.")},
    }

    async def scenario():
        async with serving():
            gone = {}
            for case, more in [*odd.items(), *settled.items()]:
                await side.write({path: note("Nothing.") for path in gone if path not in more and not path.endswith(f"/{name}.md")} | pages | more)
                for path in gone:
                    if path not in more and path.endswith(f"/{name}.md"):
                        raise AssertionError("a page of this name would stay")
                assert (list(await names(side)) == ["zelkova press"]) is (case in odd), case
                gone = {} if case in ("a page",) else more

    asyncio.run(scenario())
    assert side.told["served"] == 2 * (len(odd) + len(settled))


def test_a_file_settles_a_name_with_an_ending(side):
    async def scenario():
        async with serving():
            pages = telling("See [[plans/scan.pdf]] and [[Node.js]].", "[[plans/scan.pdf]], [[Node.js]].")
            await side.write(pages)
            assert set(await names(side)) == {"plans/scan.pdf", "node.js"}
            for place in (side.root / "plans", side.root / side.managed):
                place.mkdir(exist_ok=True)
            (side.root / "plans/scan.pdf").write_bytes(b"%PDF-1.4\n")
            assert set(await names(side)) == {"node.js"}
            (side.root / side.managed / "Node.js").write_text("1\n")
            assert set(await names(side)) == set()

    asyncio.run(scenario())
    assert side.told["served"] == 6


def test_the_pages_that_count_for_a_name_are_those_of_python(side):
    """One page links the name. Each of these is a second one, or none."""
    link = "See [[Zelkova Press]]."
    cases = {
        "Notes/Insights/Second.md": (note(link), True), "Sources/Second.md": (note(link), True), "Evidence/Second.md": (note(link), True),
        "Notes/Insights/index.md": (note(link), False), "Notes/Insights/log.md": (note(link), False),
        "Entities/Organizations/Second.md": (note(link), False), "Entities/Second.md": (note(link), False), "Second.md": (note(link), True),
        "Notes/Insights/Old.md": (note(link, status="superseded"), False), "Notes/Insights/Kept.md": (note(link, status="abandoned"), None),
        "Notes/Insights/Draft.md": (note(link, status="draft"), None), "Notes/Insights/Odd.md": (note(link, status="polished"), True),
        "Notes/Insights/Listed.md": (note(link, status="[superseded]"), True), "Notes/Insights/Number.md": (note(link, status="7"), True),
        "Notes/Insights/Bare.md": (link, True), "Notes/Insights/No end.md": (note(link)[:-1], True), "Notes/Insights/Empty.md": ("", False),
        "Notes/Insights/Head.md": ("---\ntype: insight\n---", False), "Notes/Insights/Header.md": ("---\ntype: insight\nnote: '[[Zelkova Press]]'\n---\nOak.\n", False),
        # What a page says of its own origin is no text of it, but in the folders of captures.
        "Notes/Insights/Origin.md": (note(f"Oak.\n\n<!-- exomem-origin tool: {link} -->", title="Origin"), None),
        "Sources/Origin.md": (note(f"Oak.\n\n<!-- exomem-origin tool: {link} -->", title="Origin"), None),
        # The full-width spelling of its own name.
        "Notes/Insights/Own.md": (note("See [[\uff3aelkova Press]].", title="Zelkova Press"), False),
        "Notes/Insights/Windows.md": (note(link).replace("\n", "\r\n"), None), "Notes/Insights/Rare.md": (note(f"Oak.\u2028{link}\x0bTin."), True),
        "Notes/Insights/Spread.md": (note(link, "tags:", "", "  - oak", "", "  - ash"), True),
    }

    async def scenario():
        async with serving():
            await side.write({"Notes/Insights/First.md": note(link)})
            assert await names(side) == {}
            for path, (text, is_counted) in cases.items():
                await side.write({path: text})
                found = await names(side)
                if is_counted is not None and "Own" not in path:
                    assert ("zelkova press" in found) is is_counted, path
                await side.write({path: "Nothing.\n"})

    asyncio.run(scenario())
    assert side.told["served"] == 2 * (len(cases) + 1)


def test_a_file_that_is_no_page_of_the_store_adds_no_link(side, monkeypatch):
    link = "See [[Zelkova Press]]."

    async def scenario():
        async with serving():
            await side.write({"Notes/Insights/First.md": note(link), "Notes/Insights/Bytes.md": note(link).encode() + b"\xff"})
            assert await names(side) == {}
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            folder = (side.root / side.path("Notes/Insights/First.md")).parent
            (folder / "Loose.md").write_text(note(link))
            (folder / "Symbolic.md").symlink_to(folder / "First.md")
            assert await names(side) == {}
            # A hidden folder is no folder of the store, so its files are pages.
            (folder / ".kept").mkdir()
            (folder / ".kept/Second.md").write_text(note(link))
            kept = await names(side)
            assert set(kept) <= {"zelkova press"}

    asyncio.run(scenario())
    assert side.told["served"] == 6


# --- Names that plain text tells of --------------------------------------------------------------


def test_a_name_in_plain_text_is_found_exactly_as_python_finds_it(side):
    """The twins of the cases that `tests/test_entity_lifecycle_substrate.py` has, each with a name of its own."""
    shared = {f"s{at}": "Sources/oak" for at in range(3)}
    chain = [("Sources/oak", "Sources/ash"), ("Sources/oak", "Sources/elm"), ("Sources/tin", "Sources/elm")]

    async def scenario():
        async with serving():
            pages = {
                **telling(*told("juniper circle"), name="Plain"), **telling(*told("cobalt shop")[:2], name="Two pages"),
                **telling(*told("shared shop"), name="One origin", **shared), **telling(*["amber shop is an organization."] * 3, name="One facet"),
                **telling("birch guild is an organization.", "I work with birch guild.", "I use birch guild.", name="Witness"),
                **telling("I work with aspen guild.", "I use aspen guild.", "I attend aspen guild.", name="No witness"),
                **telling("\u5317\u65b9\u5708 is an organization.", "We use \u5317\u65b9\u5708.", "organization \u2014 \u5317\u65b9\u5708!", name="Script"),
                **telling("river passage again.", "At river passage.", "A river passage.", name="Quiet"),
                **{f"Notes/Insights/Chain {at}.md": note(text, f"sources: ['[[{left}]]', '[[{right}|x]]']")
                   for at, (text, (left, right)) in enumerate(zip(told("chain works"), chain, strict=True))},
                **{f"Notes/Insights/Said {at}.md": note(text, f"{key}: {value}") for at, (text, (key, value)) in enumerate(zip(
                    told("session works"), (("session", "A b"), ("conversation_ref", "a  B"), ("thread_ref", "7")), strict=True))},
                **{f"Notes/Insights/Apart {at}.md": note(text, f"session_ref: {at}") for at, text in enumerate(told("apart works"))},
                **{f"Notes/Insights/Cited {at}.md": note(text, f"sources: {source}") for at, (text, source) in enumerate(zip(
                    told("cited works"), ("tin.md", "['[[Oak#a|b]] and [[elm]]', [ash]]", "[7, '[[beech]]']"), strict=True))},
            }
            await side.write(pages)
            found = await names(side)
            assert set(found) == {"juniper circle", "birch guild", "\u5317\u65b9\u5708", "apart works", "cited works"}
            assert found["juniper circle"]["candidate_state"] == "promotion" and found["juniper circle"]["facet_count"] == 3
            assert found["birch guild"]["role_or_membership_language"] == ["work.work_with"]
            assert found["cited works"]["origin_count"] == 3 and all(origin.startswith("source:") for origin in found["cited works"]["origins"])
            # A link of a name that text tells of gives both reasons, and its page is among the pages.
            await side.write(telling("See [[juniper circle]].", "[[Juniper Circle]]", name="Linking"))
            both = (await names(side))["juniper circle"]
            assert both["reasons"] == [entity_recurrence.REASON_UNRESOLVED_IDENTITY_RECURS, entity_recurrence.REASON_ORDINARY_IDENTITY_RECURS]
            assert both["page_count"] == 5 and both["context_count"] == 3

    asyncio.run(scenario())
    assert side.told["served"] == 4


#: Lines whose frames both sides must read alike. Each stands on a page beside one witness, which makes every name that a
#: line gives a match of an entity or not: an entity of each name is there, so that relations alone suffice.
LINES = (
    "- organization: Oak Mill.", "* organization : Oak Mill;", "+  Oak Mill is an organization", "> Oak Mill was the organization!", ">- Oak Mill is a organization.",
    "-Oak Mill is an organization.", "# Oak Mill is an organization.", "Oak Mill  is  organization.", "Oak Mill are organizations.", "ORGANIZATION: OAK MILL",
    "organization\u2014Oak Mill", "organization :: Oak Mill", "organization: : Oak Mill", "Uses: Oak Mill, Tin Yard; , Ash's Hall .", "uses:", "uses: .", "uses: ,.",
    "uses : Oak Mill ?", "Uses: Oak Mill !!", "Member of: Oak Mill", "member of Oak Mill", "Based in: Oak-Mill, Tin & Yard, Oak--Mill, -Oak, Oak'",
    "I work with Oak Mill.", "We  use  Oak Mill, Tin Yard; and Ash", "I use uses Oak Mill", "Tin Yard works with Oak Mill.", "Oak Mill works with Tin Yard.",
    "Oak Mill uses Tin Yard uses Oak Mill.", "Tin Yard uses uses Oak Mill", "Oak Mill is is an organization.", "x is an organization is an organization.",
    "Oak Mill is a an organization", "is an organization", "Is is an organization.", "the organization: Oak Mill", "I use 2026-08-31.", "I use 12:30 and Oak.", "I use 8 pm.", "I use 08h30.",
    "I use this.", "I use of the.", "I use organization.", "I use 12345.", "I use 7 Oak.", "I use one two three four five six seven eight nine.", "I use one two three four five six seven eight.",
    "I use " + "a" * 128 + ".", "I use " + "a" * 129 + ".", "I use a.", "I use \u00e9.", "I use Caf\u00e9.", "I use Cafe\u0301.", "I use \ufb01r mill.", "I use Stra\u00dfe Mill.", "I use \u0130ris Mill.",
    "\u0130ris Mill is an organization.", "\ufb01r \ufb01 is an organization.", "\u1e9e mill works with Tin Yard.", "I \uff55\uff53\uff45 Oak Mill.", "I u\u017fe Oak Mill.", "I use\u00a0Oak\u00a0Mill.",
    "I use Oak\u2003Mill.", "I use \u1f80 Mill.", "\u0149 mill is an organization.", "I use [[Hidden|Oak Mill]].", "I use [[Oak Mill]].", "I use oak[[Hidden|]]mill.", "I use [Oak Mill](a.md).", "I use [Oak Mill](a b).",
    "I use `Oak Mill`.", "`I use` Oak Mill.", "I use **Oak Mill**.", "I use Oak_Mill.", "I use Oak/Mill.", "I use Oak\u2019s Mill.", "I use Oak\u2011Mill.", "I use Oak\u200bMill.", "I use Oak\tMill.",
    "I use\tOak Mill.", "I use Oak Mill\u2026", "I use Oak Mill\u3002", "I use Oak Mill \u00bd.", "I use Oak Mill \u2167.", "I use \u0663 Mill.", "I use Oak | Tin.", "We're use Oak Mill.",
    "I use [[a|b|Oak Mill]].", "I use [[a[b|Oak Mill]].", "I use ![[Hidden|Oak Mill]].", "I use [x][Oak Mill](a).", "organization\u2014\u2014Oak Mill", "I  organise Tin Yard.", "Tin Yard belongs to Oak Mill, belong to Tin Yard.",
    "I use Tin Yard belong to Oak Mill.", "Tin Yard belong to Tin Yard.", "Shared belongs to Oak Mill.", "Oak Mill uses Shared.", "Tin uses Oak Mill.", "Tin Yard uses Oak Mill. Tin Yard Hall uses Oak Mill.",
    "Tin Yard Hall uses uses Tin Yard.", "I use Oak Mill\u00a0.", "uses: Oak Mill\u00a0.", "uses: \u00a0", "\u00a0- uses: Oak Mill", "I use \u200b.", "I use Oak\u00adMill.", "I use O\u0308ak \u0308.", "I use \u0308ak.",
)


def framed(text: str, registry: entity_recurrence.RegistryIndex) -> tuple:
    return entity_recurrence.extract_identity_frames(text, path="a.md", origin="a", entity_types=entity_types.core_registry(), registry=registry)


def test_a_line_tells_of_the_names_that_python_reads(side):
    """Each name that Python reads from a line is made an entity, so that its frames alone show it, and each line is
    told with two others on three pages."""
    anchors = {"Tin Yard": (), "Tin Yard Hall": (), "Uses Hall": ("uses",), "First": ("shared",), "Second": ("Shared",)}

    async def scenario():
        async with serving():
            entries = tuple(entity_recurrence.RegistryEntry(path=side.path(f"Entities/Organizations/{title}.md"), title=title,
                                                            identities=frozenset(map(entity_recurrence.identity_key, (title, *aliases))),
                                                            names=(title, *aliases), tokens=frozenset(), entity_type="organization", entity_family="organization")
                            for title, aliases in anchors.items())
            index = entity_recurrence.RegistryIndex(entries=entries, identities=frozenset().union(*(entry.identities for entry in entries)))
            read = {row.identity: row.display for line in LINES for row in framed(line, index)}
            assert len(read) > 25, sorted(read)
            pages = {path: text for title, aliases in anchors.items() for path, text in entity(title, *aliases).items()}
            # Two more facets of each name, on pages of their own.
            for at, extra in enumerate(("organization: {}", "{} was an organization", "{} were an organization")):
                pages[f"Notes/Insights/Extra {at}.md"] = note("\n".join(extra.format(name) for name in read.values()))
            for at, line in enumerate(LINES):
                pages[f"Notes/Insights/Line {at:03d}.md"] = note(line)
            await side.write(pages)
            found = await names(side)
            assert len(found) > 25, sorted(found)
            shown = {context["path"] for meta in found.values() for context in meta["contexts"]}
            assert len([path for path in shown if "/Line " in path]) > 30

    asyncio.run(scenario())
    assert side.told["served"] == 2


#: What stands where a name can stand. Each is told three times, so one that only one side takes for a name is a finding there.
SPANS = (
    "12345", "2026-08-31", "2026-8-1", "8 pm", "8:30am", "\u0668 pm", "08h30", "24h10", "half eight", "8 o'clock pm", "this", "the of", "the mill", "I we",
    "organization", "Organization", "the organization", "a/b", "a_b", "a--b", "a - b", "a & b", "&b", "b'", "\u2019b", "O\u2019Hall", "a+b", "a\u2010b", "a\u200db", "a\u00adb",
    "one two three four five six seven eight", "one two three four five six seven eight nine", "a-b-c-d-e-f-g-h", "a-b-c-d-e-f-g-h-i", "x", "\u00e9", "7", "7a", "7\u0301",
    "\u0301\u0301", "\u2167", "\u00bd", "\u4e8c", "\ufdfa", "z" * 128, "z" * 129, "\u00e9" * 64, "\u00e9" * 65, "\ufb03" * 43, "\u00df" * 64, "\u1e9e" * 43, "`oak`", "**oak**",
    "[oak](b)", "[[oak]]", "[[b|oak elm]]", "a\u3000b", "a\u2003b", "a\x1fb", "a\u0085b",
)


def test_a_span_is_a_name_when_python_takes_it_for_one(side):
    dice = random.Random(20260309)
    # A letter, a mark, a number, a sign or a space between two letters, of each script that this Python knows.
    known = [chr(at) for at in range(0xa0, 0x20000) if unicodedata.category(chr(at)) not in ("Cn", "Co", "Cs")]
    odd = [c for c in known if unicodedata.category(c)[0] in "MNZPSC"]
    drawn = [f"q{c}{at:x}q" for at, c in enumerate(dice.sample(known, 120) + dice.sample(odd, 120))]

    async def scenario():
        async with serving():
            frames = ("organization: {}", "{} is an organization", "Membership: {}")
            for spans in (SPANS, drawn[:120], drawn[120:]):
                pages = telling(*("\n".join(frame.format(span) for span in spans) for frame in frames))
                await side.write(pages)
                args = {"categories": [NAMES], "detail": "full"}
                # A letter that the versions of Python do not all know alike leaves the call to Python, so it is taken out.
                reply = await side.same(args, ("name_unresolved",))
                if reply is None:
                    settled = [span for span in spans if unicodedata.ucd_3_2_0.category(span[1]) != "Cn"]
                    await side.write(telling(*("\n".join(frame.format(span) for span in settled) for frame in frames)))
                    reply = await side.same(args)
                assert 10 < len(reply["findings"]) < len(spans)

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_generated_lines_tell_of_the_same_names(side):
    """Lines of the words and the signs that the frames are made of, in any order."""
    dice = random.Random(20260611)
    parts = ("Oak", "Tin Yard", "oak", "\u0130ris", "is", "was", "are", "a", "an", "the", "organization", "Concept", "uses", "use", "work with", "member of", "belongs to",
             "I", "we", ":", ":", "\u2014", ",", ".", ";", "!", "?", "-", "*", "+", ">", "#", "`", "**", "[[", "]]", "|", "[[Oak|Tin Yard]]", "[[Tin Yard]]", "(a)", "[Oak](b)",
             "Membership", "Location", "'", "&", "\u00a0", "\t", "1", "\ufb01r", "Ash Hall", "Shared")

    held = ("Oak", "oak", "Tin Yard", "Ash Hall", "\u0130ris", "Shared", "fir", "\ufb01r", "Oak uses Tin Yard")
    shapes = (("{}", "is", "an", "organization"), ("{}", "was", "a", "Concept"), ("organization", ":", "{}"), ("Concept", "\u2014", "{}"), ("I", "use", "{}"),
              ("we", "work with", "{}"), ("{}", "uses", "{}"), ("{}", "belongs to", "{}"), ("Membership", ":", "{}", ",", "{}"), ("Location", ":", "{}"))

    def line() -> str:
        """The words of one frame, of which some are lost and some come from elsewhere."""
        words = [dice.choice(held) if word == "{}" else word for word in dice.choice(shapes)]
        for _ in range(dice.choice((0, 0, 1, 1, 2, 3))):
            at = dice.randrange(len(words))
            words[at:at + dice.randrange(2)] = [dice.choice(parts)]
        return "".join(word + dice.choice((" ", " ", " ", "  ", "")) for word in words)

    async def scenario():
        async with serving():
            found = 0
            for _turn in range(3):
                pages = entity("Tin Yard", "shared") | entity("Ash Hall", "Shared", "oak hall") | entity("I", "we", file="speaker")
                for at in range(24):
                    pages[f"Notes/Insights/Leaf {at}.md"] = note("\n".join(line() for _ in range(60)))
                await side.write(pages)
                found += len((await side.same({"categories": [NAMES], "detail": "full"}))["findings"])
            assert found > 20, found

    asyncio.run(scenario())
    assert side.told == {"served": 3}


def test_a_name_with_an_entity_asks_for_links_or_for_a_choice(side):
    async def scenario():
        async with serving():
            circle = entity("Juniper Circle", "The Circle")
            bodies = [TOLD[at % 2 * 2].format("juniper circle") for at in range(10)]
            await side.write(circle | telling(*bodies))
            open_ = (await names(side))["juniper circle"]
            assert open_["candidate_state"] == "hydration" and open_["resolved_entity"]["matched_by"] == "title"
            assert len(open_["disconnected_contexts"]) == 8 and open_["remaining_disconnected_count"] == 2
            # A link in the sentence joins the page, and so does a relation. A link elsewhere on the page does not.
            joined = [
                "[[Juniper Circle|juniper circle]] is an organization.", "Membership: [[The Circle|juniper circle]].", "Membership: juniper circle. See [[Juniper Circle]].",
                "Membership: juniper circle.\n\n## Relations\n\n- relates_to [[Juniper Circle]]\n",
                f"Membership: juniper circle.\n\n- supports: [[{side.path('Entities/Organizations/Juniper Circle')}|x]]\n",
                "Membership: juniper circle.\n\n## Relations\n\n- likes [[Juniper Circle]]\n", "- Membership: [[Entities/Organizations/Juniper Circle.md#a|juniper circle]]",
                "juniper circle is an organization.\n\n[[Juniper Circle]]\n", "x, [[Juniper Circle|juniper circle]] is an organization, y", "Membership: [[Oak|juniper circle]].",
            ]
            await side.write(telling(*joined))
            left = (await names(side))["juniper circle"]
            assert 0 < left["disconnected_context_count"] < 10
            await side.write(telling(*[joined[0], joined[1]] * 5))
            assert await names(side) == {}
            # A long sentence is cut before Python compares it.
            words = "x " * 130
            await side.write(telling(*[f"{words}, [[Juniper Circle|juniper circle]] is an organization", f"Membership: {words}, [[Juniper Circle|juniper circle]]", bodies[0]] * 3, "Oak."))
            await names(side)
            # Two entities have the name.
            await side.write(telling(*told("shared circle"), *["Oak."] * 7) | entity("First", "shared circle") | entity("Second", "Shared Circle"))
            both = (await names(side))["shared circle"]
            assert both["candidate_state"] == "ambiguous" and [entry["matched_by"] for entry in both["resolution_candidates"]] == ["alias", "alias"]
            many = {path: text for at in range(10) for path, text in entity(f"Copy {at}", "shared circle").items()}
            await side.write(many)
            assert (await names(side))["shared circle"]["omitted_resolution_candidate_count"] == 4

    asyncio.run(scenario())
    assert side.told["served"] == 12


def test_one_name_for_different_things_is_told_apart(side):
    async def scenario():
        async with serving():
            kinds = [frame.format(name="shared label", kind=kind) for kind in ("organization", "concept")
                     for frame in ("{name} is an {kind}.", "{kind}: {name}.", "{name} was a {kind}.")]
            await side.write(telling(*kinds))
            parted = (await names(side))["shared label"]
            assert parted["candidate_state"] == "ambiguous" and len(parted["incompatible_components"]) == 2
            # A fragment that does not suffice alone parts nothing.
            await side.write(telling(*kinds[:4], "Oak.", "Tin."))
            assert (await names(side))["shared label"]["candidate_state"] == "promotion"
            # More groups, pages, origins and facets than are shown.
            await side.write(telling(*["Oak."] * 6) | entity("Shared Label", file="shared"))
            pages = {}
            for at in range(10):
                pages |= entity(f"Anchor {at:02d}") | telling(*(f"shared label {verb} Anchor {at:02d}." for verb in ("works with", "uses", "attends")), name=f"Part {at:02d}")
            verbs = list(entity_recurrence.PREDICATE_TABLE["relation"])[:12]
            pages |= telling(*(f"shared label {verb} Anchor 00." for verb in verbs), *(f"Anchor 00 {verb} shared label." for verb in verbs), name="Crowd")
            await side.write(pages)
            crowd = (await names(side))["shared label"]
            assert crowd["incompatible_component_count"] == 10 and crowd["incompatible_components_truncated"] == 2
            assert crowd["incompatible_components"][0]["facets_truncated"] > 0 and crowd["facets_truncated"] > 0 and crowd["origins_truncated"] > 0

    asyncio.run(scenario())
    assert side.told["served"] == 6


def test_the_types_of_the_vault_name_things_too(side):
    """The registry of the vault gives nouns, folders and families, and a noun can fold to more letters."""
    def kind(folder: str, label: str, *nouns: str, parent: str | None = None) -> dict:
        given = {"folder": folder, "label": label, "aliases": [], "cue_nouns": list(nouns), "capture_guidance": f"A lasting {label.casefold()}.", "status": "active"}
        return given if parent is None else {**given, "parent": parent}

    async def scenario():
        async with serving():
            kinds = {"community": kind("Communities", "Community", "community", "stra\u00dfe", "\u0130dea", "big community", parent="organization")}
            kinds |= {f"kind-{at:02d}": kind(f"Kinds{at:02d}", f"Kind {at:02d}", "collective") for at in range(11)}
            text = yaml.safe_dump({"schema_version": 1, "entity_types": kinds}, sort_keys=False, allow_unicode=True)
            pages = {"_Schema/entity-types.yaml": text}
            for name, frames in {
                "amber guild": ("{} is a community.", "I use {}.", "I attend {}."), "ash guild": ("{} is a STRASSE.", "Stra\u00dfe: {}", "I use {}."),
                "elm guild": ("{} is an \u0130dea.", "\u0130dea \u2014 {}", "I use {}."), "oak guild": ("{} is a collective.", "I use {}.", "I attend {}."),
                "tin guild": ("{} is a big community.", "big community: {}", "community: {}"),
            }.items():
                pages |= telling(*(frame.format(name) for frame in frames), name=f"Of {name}")
            await side.write(pages)
            found = await names(side)
            assert set(found) == {"amber guild", "ash guild", "elm guild", "oak guild", "tin guild"}
            assert found["amber guild"]["entity_families"] == ["organization"] and found["oak guild"]["omitted_type_cue_count"] == 3
            assert side.path("_Schema/entity-types.yaml") in side.recorded
            # An entity of the new type settles a name, and its folder makes a link into it a path.
            await side.write(entity("Zinc Guild", kind="community", folder="Communities")
                             | telling("[[Communities/Fern]] [[Zinc Guild]]", "[[Fern]] [[Communities/Zinc Guild]]", name="Linking"))
            more = await names(side)
            assert set(more) - set(found) == {"fern"}
            # The registry changed after the worker read it.
            frame = await asyncio.to_thread(side.frame, [NAMES])
            await side.write({"_Schema/entity-types.yaml": text.replace("Communities", "Circles")})
            now = await asyncio.to_thread(side.frame, [NAMES])
            stale = await asyncio.to_thread(lambda: side.engine.request("audit", {"categories": [NAMES]}, **{**now, "state": frame["state"]}))
            assert stale.status != "served"
            await names(side)
            # Of a file that is no registry both read the shipped types alone.
            await side.write({"_Schema/entity-types.yaml": "nothing: [\n"})
            assert set(await names(side)) < set(found) | {"fern", "zinc guild"}

    asyncio.run(scenario())
    assert side.told["served"] == 8


def test_what_only_python_reads_leaves_the_names_to_python(side, monkeypatch):
    wanted = {"categories": [NAMES]}

    async def scenario():
        async with serving():
            pages = telling("See [[Zelkova Press]].", "[[Zelkova Press]]")
            await side.write(pages)
            assert len(await names(side)) == 1
            for text, reason in (
                (note("See [[Oak \u1acf]]."), "name_unresolved"), (note("Oak.", title="Oak \u1acf"), "name_unresolved"),
                (note("Oak.", "a: &x 1", "b: *x"), "page_unported"), (note("Oak.", "just words"), "page_unported"),
            ):
                await side.write({"Notes/Insights/Odd.md": text})
                await side.refused(wanted, reason)
            await side.write({"Notes/Insights/Odd.md": "Oak.\n"})
            assert len(await names(side)) == 1
            # A page that waits for its index can have a title that the links do not know yet.
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            late = side.path("Notes/Insights/Late.md")
            writes = [vault.PlannedWrite(path=side.root / late, content=note("[[Zelkova Press]]"))]
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: vault.batch_atomic_write(writes, vault_root=side.root))
            assert underived(side.root, late), "the case reads a page that its derivation has not reached"
            await side.same(wanted, ("derivation_behind",))

    asyncio.run(scenario())
    assert side.told["served"] in (4, 5) and side.told["name_unresolved"] == 2 and side.told["page_unported"] == 2


@pytest.mark.parametrize("rule", ["excluded", "readonly"])
def test_a_rule_for_a_folder_leaves_the_names_to_python(side, rule):
    async def scenario():
        async with serving():
            await side.write(telling("See [[Zelkova Press]].", "[[Zelkova Press]]"))
            assert len(await names(side)) == 1
            access.access_config_path(side.root).write_text(f"{rule}:\n  - Private\n")
            served = await asyncio.to_thread(side.ask, {"categories": [NAMES]})
            assert served.status == "not_served" and served.reason in ("governance", "args_unported"), served

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_generated_vaults_give_the_same_names(side):
    dice = random.Random(20261102)
    given = ("Oak Mill", "oak mill", "Tin Yard", "Ash's Hall", "Stra\u00dfe", "strasse", "Caf\u00e9 Nord", "Cafe\u0301 Nord", "Elm-Works", "Product 2.0", "Fir & Pine")
    frames = ("{} is an organization.", "organization: {}.", "Uses: {}, {}.", "I work with {}.", "We use {}, and {}.", "{} works with {}.", "{} was a concept.",
              "- Membership: {}", "See [[{}]] and [[{}|it]].", "I use [[{}|{}]].", "[[Notes/{}]]", "{} uses {}. {} attends {}.", "## {}", "`{}`")

    async def scenario():
        async with serving():
            found = 0
            for _turn in range(5):
                pages = {}
                for at in range(5):
                    name = dice.choice(given)
                    kind, folder = dice.choice((("organization", "Organizations"), ("concept", "Concepts")))
                    pages |= entity(name, *dice.sample(given, dice.randrange(2)), kind=kind, folder=folder, file=f"e{at}", status=dice.choice(("active", "active", "archived")))
                for at in range(40):
                    body = "\n\n".join(dice.choice(frames).format(*(dice.choice(given) for _ in range(4))) for _ in range(dice.randrange(1, 5)))
                    if dice.random() < 0.2:
                        body += f"\n\n## Relations\n\n- relates_to [[{dice.choice(given)}]]"
                    more = [f"sources: ['[[Sources/{dice.choice('abcdefghijkl')}]]']"] if dice.random() < 0.4 else []
                    pages[f"Notes/Insights/Leaf {at}.md"] = note(body, *more, status=dice.choice(("active", "active", "active", "superseded")))
                await side.write(pages)
                found += len(await names(side))
            assert found > 25, found

    asyncio.run(scenario())
    assert side.told["served"] == 10
