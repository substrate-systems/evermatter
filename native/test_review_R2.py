"""Review of the standing facts and the pages of a task: `recall/units/` and `recall/work/` of the read engine.

``PYTHONPATH=tests pytest -p conftest native/test_review_R2.py`` runs it. The generator writes small vaults that are full
of rules, preferences and profiles, and changes them between the requests while one engine keeps running.
``EVERMATTER_REVIEW_SECONDS``, ``EVERMATTER_REVIEW_SEED`` and ``EVERMATTER_REVIEW_LOG`` give it a longer run.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import random
import re
import sys
import time
import types
import uuid
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from _public_call import public_call  # noqa: E402
from test_read_page_parity import call, stored  # noqa: E402
from test_recall_hunt import (  # noqa: E402
    FIRST_NOTE,
    Tally,
    Vault,
    change,
    collected,
    compared,
    coordinator_url,  # noqa: F401
)
from test_recall_parity import (  # noqa: E402
    at_one_time,
    built_engine,  # noqa: F401
    difference,
    engine,  # noqa: F401
    indexed,
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    seed,
    store_vault,
)
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    domain_profiles,
    due_state,
    init,
    kbdir,
    positions,
    read_engine_client,
    read_engine_search_state,
    readiness,
    source_corrections,
    stance,
    standing_rules,
)
from evermatter.collection_store import capability  # noqa: E402
from evermatter.governance import principal  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(4000)
ONE = pytest.mark.parametrize("engine", [1 << 30], indirect=True)

NOTES = "Knowledge Base/Notes/Insights"
SCHEMA = "Knowledge Base/_Schema"


def page(name: str, body: str, **fields: str) -> dict[str, str]:
    """A note by its title, with an identity that follows from the title."""
    front = {"evermatter_id": str(uuid.uuid5(uuid.NAMESPACE_URL, name)), "type": "insight", "status": "active", "title": name,
             "updated": "2026-09-01"} | fields
    lines = "\n".join(f"{key}: {value}" for key, value in front.items() if value)
    return {f"{NOTES}/{name.lower().replace(' ', '-')}.md": f"---\n{lines}\n---\n\n# {name}\n\n{body}\n"}


async def both(client, engine_client, root: Path, packets: list, args: dict):  # noqa: F811
    """Python's packet, what the engine served, and where they differ. Two answers count only when one state of the store
    gave both: a pass in the background can end between them."""
    for _ in range(20):
        packet, served, _took = await compared(client, engine_client, root, packets, args)
        if packet is None or served.status != "served":
            return packet, served, ""
        found = difference(packet, at_one_time(packet, served.reply))
        if not found:
            break
        if len({reply["generation"]["freshness_key"] for reply in (packet, served.reply)}) == 1:
            packet, served, _took = await compared(client, engine_client, root, packets, args)
            if packet is None or served.status != "served":
                return packet, served, ""
            found = difference(packet, at_one_time(packet, served.reply))
            break
        await asyncio.sleep(0.5)
    return packet, served, found


def told(engine, tmp_path, monkeypatch, packets, url: str, steps, said: list | None = None):  # noqa: F811
    """What Python and the engine say at each request of ``steps``, while one engine keeps running.

    A step is a request, a mapping of pages to write under ``write``, or a coroutine function of the client and the vault
    that names the pages it changed. The engine may refuse a request: its reply is then None. ``said`` fills as they are asked.
    """
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)
    said = [] if said is None else said
    with store_vault(tmp_path, monkeypatch, url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)

        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", FIRST_NOTE)
                for step in steps:
                    if callable(step) or "write" in step:
                        if callable(step):
                            changed = await step(client, root)
                        else:
                            changed = await asyncio.to_thread(seed, root, step["write"])
                        await settled(root, [path for path in changed if path.endswith(".md")])
                        await asyncio.to_thread(due_state.reconcile, root)
                        await asyncio.to_thread(indexed, root)
                        continue
                    packet, served, _found = await both(client, engine_client, root, packets, step)
                    reply = at_one_time(packet, served.reply) if served.status == "served" else None
                    said.append((packet, reply, served.reason))

        readiness.reset()
        try:
            asyncio.run(scenario())
        finally:
            readiness.reset()
    return said


def same(said) -> list[dict]:
    """Python's packets, when the engine gave each of them too."""
    for packet, reply, reason in said:
        assert reply is not None, reason
        assert not difference(packet, reply), difference(packet, reply)[:3000]
    return [packet for packet, _reply, _reason in said]


# ---------------------------------------------------------------------------------------------- the generator

#: Few words, so that many pages share them and score alike.
STEMS = ("willow", "trellis", "chisel", "mallet", "quarry", "fern", "atlas", "folio", "orchard", "spindle", "grindstone")
FIRST = ("Hollow", "Amber", "Küla", "Osier", "Tarred", "Quiet", "Ninth", "Lowland", "Bevelled", "Zinc", "Eastern", "Plum")
OTHER = ("käsiraamat", "õunapuu", "Straße", "cafe\u0301", "café", "naïve", "ﬁeld", "🌿", "🧰 tools", "İris", "ılık", "e\u0301tude")
SCRIPTS = ("Папоротник растёт", "Βιβλίο στο ράφι", "道具箱", "كتاب قديم", "ᲀᲁ", "𞤀𞤣")
#: Days around today, where a rule begins and ends, and a few at the edge of a month or a year.
DAYS = (*((dt.date.today() + dt.timedelta(days=days)).isoformat() for days in (0, 0, -1, 1, -2, 2, 7, -30)),
        "2025-12-31", "2027-01-01", "2024-02-29", "2027-06-15")
CUES = ("due", "by", "before", "until ", "no later than", "expires on", "seen", "written", "DUE:", "tıll", "deadline -")


class Standing(Vault):
    """A vault whose pages mostly hold rules and preferences, and whose requests mostly reach them."""

    def __init__(self, rng: random.Random, nested: bool) -> None:
        super().__init__(rng, nested)
        self.wild, self.odd = False, rng.random() < 0.1
        self.scripts = rng.random() < 0.1
        self.statuses = ["active"] * 9 + ["superseded", "archived", "draft", ""]
        self.titles: list[str] = []
        #: Whether some blocks speak of a block of another page. The engine leaves most of those to Python.
        self.across = rng.random() < 0.25

    def say(self, least: int = 2, most: int = 7) -> str:
        rng = self.rng
        words = [rng.choice(STEMS) for _ in range(rng.randint(least, most))]
        if rng.random() < 0.2:
            words.insert(rng.randint(0, len(words)), rng.choice(OTHER))
        if self.scripts and rng.random() < 0.2:
            words.append(rng.choice(SCRIPTS))
        if rng.random() < 0.1:
            words.append(rng.choice(("and so on " * rng.choice((8, 30, 90)), "x" * 200)).strip())
        return " ".join(words)

    def heading(self) -> str:
        rng = self.rng
        if self.titles and rng.random() < 0.1:
            return rng.choice(self.titles)
        title = f"{rng.choice(FIRST)} {rng.choice((*STEMS, *STEMS, *OTHER[:9]))}"
        if rng.random() < 0.3:
            title += f" {rng.choice(('rules', 'plan', 'notes', 'index', 'hub', 'v2', '(old)'))}"
        self.titles.append(title)
        self.names.append(title)
        return title

    def block(self, anchors: list[str]) -> str:
        """One unit: in one line, or as a heading with rows."""
        rng = self.rng
        anchor = rng.choice(("soak", "bend", "Edge", "u1", "a-7", "k_2", "z.z", "p9", "q3", "r4", "t5", "w6", "v8", "n0"))
        anchor = anchor if anchor not in anchors else f"{anchor}{len(anchors)}"
        kind = rng.choice(("rule", "rule", "decision", "preference", "preference", "constraint", "finding", "technique", "goal", "fact"))
        if rng.random() < 0.4:
            anchors.append(anchor)
            tail = rng.choice(("", "", f" ({rng.choice(CUES)} {rng.choice(DAYS)})", f" ({rng.choice(DAYS)})", " #willow", " (seen)"))
            named = f" ^{anchor}" if rng.random() < 0.85 else ""
            return f"- [{kind}] {self.say()}{tail}{named}"
        rows = [f"- id: {anchor}"] if rng.random() < 0.95 else []
        if rng.random() < 0.6:
            rows.append(f"- category: {kind}")
        if self.across and rng.random() < 0.1:
            # The engine must not lose such a mark. It leaves the page to Python.
            rows.append(rng.choice(("- credence: unlikely", "- asserted_by: the miller", "- modality: planned", "- verdict: refuted")))
        dates = sorted((rng.choice(DAYS), rng.choice(DAYS)))
        for key, chance, value in (
            ("as_of", 0.35, dates[0]), ("until", 0.35, dates[1]), ("check_by", 0.35, rng.choice(DAYS)),
            ("context", 0.3, f"{rng.choice(CUES)} {rng.choice(DAYS)}, {rng.choice(CUES)} {rng.choice(DAYS)}"),
            ("tags", 0.1, "willow, fern/leaf"),
        ):
            if rng.random() < chance:
                rows.append(f"- {key}: {value}")
                if key in ("as_of", "until") and rng.random() < 0.3:
                    rows.append(f"- {key}_precision: {rng.choice(('day', 'month', 'year'))}")
        if anchors and rng.random() < 0.4:
            old = rng.choice(anchors)
            relation = rng.choice(("supersedes", "supersedes", "supersedes", "refines", "supports", "contradicts"))
            rows.append(f"- relations: {relation}: {rng.choice((f'[[#{old}]]', f'[[#^{old}]]', f'#{old}'))}")
        elif self.across and self.titles and rng.random() < 0.2:
            page = Path(rng.choice(list(self.pages))).stem if self.pages else rng.choice(self.titles)
            rows.append(f"- relations: {rng.choice(('supersedes', 'refines'))}: [[{page}{rng.choice(('#soak', '#bend', '#Edge', ''))}]]")
        anchors.append(anchor)
        word = {"decision": "Decision", "constraint": "Constraint"}.get(kind, "Claim")
        return f"## {word}\n" + "\n".join(rows) + f"\n\n{self.say()}.\n"

    def body(self, title: str) -> str:
        rng, anchors = self.rng, []
        parts = [f"# {title}"]
        if rng.random() < 0.5:
            parts.append(self.say(3, 9) + rng.choice((".", "!", "?\nmore", "")) + f" {self.link()}")
        parts += [self.block(anchors) for _ in range(rng.choice((0, 1, 2, 3, 3, 5, 9)))]
        if rng.random() < 0.4:
            parts.append("## Relations\n\n" + "\n".join(
                f"{rng.choice(('-', '*', '  -', '1.'))} {rng.choice(('supports', 'part_of', 'derived_from', 'contradicts', 'links_to', *(('supersedes',) if self.across else ())))}{rng.choice((' ', ': '))}{self.link()}"
                f"{rng.choice(('', '', f' because {self.say(1, 40)}', f', {self.link()} ;', ' `[[x]]`'))}"
                for _ in range(rng.randint(1, 5))))
        if rng.random() < 0.05:
            return f"# {title}\n"
        return "\n\n".join(parts) + "\n"

    def page(self) -> tuple[str, str]:
        rng, title = self.rng, self.heading()
        place = rng.random()
        front = {"type": rng.choice(("insight", "insight", "pattern", "decision", "research-note")), "status": rng.choice(self.statuses),
                 "title": json.dumps(title, ensure_ascii=False), "updated": rng.choice(DAYS)}
        folder = rng.choice(("Notes/Insights", "Notes/Patterns", "Notes/Research"))
        if place < 0.15:
            folder, front["type"] = "Notes/Profiles", "profile"
            front["topics"] = rng.choice(("[ops]", "[games]", "[media, music]", "games", "[music]", "[]"))
            if front["topics"] == "[]":
                front.pop("topics")
        elif place < 0.25:
            front["stance"] = "true"
        elif place < 0.35:
            slug = f"{rng.choice(STEMS)}-{rng.randint(1, 9)}"
            folder, front["type"], front["name"] = f"Skills/{slug}", "procedure", slug
            front["description"] = json.dumps(rng.choice((
                f"{self.say()}. {self.say()}.", f"{self.say()}!\t{self.say()}", f"{self.say(20, 60)}", f"v1.2 {self.say()}?! {self.say()}")), ensure_ascii=False)
        elif place < 0.45:
            folder, front["type"] = rng.choice(("Products", "Systems")), "note"
        for key, chance, value in (
            ("superseded_by", 0.08, lambda: f'"{self.link()}"'), ("tags", 0.1, lambda: rng.choice(("[hub]", "[willow]", "hub", "['#Hub ']"))),
            ("sources", 0.2, lambda: f'["{self.link()}"]'), ("aliases", 0.2, lambda: json.dumps([self.say(1, 2)], ensure_ascii=False)),
            ("summary", 0.2, lambda: json.dumps(self.say(2, 12), ensure_ascii=False)),
        ):
            if rng.random() < chance:
                front[key] = value()
        if not front["status"]:
            front.pop("status")
        stem = "SKILL" if folder.startswith("Skills") else title.replace("/", "-").strip(". ")
        if not self.nested and folder.startswith("Notes/") and rng.random() < 0.6:
            folder = folder.removeprefix("Notes/")
        path = f"{self.base}{folder}/{stem}.md"
        self.ids.setdefault(path, str(uuid.UUID(int=rng.getrandbits(128), version=4)))
        lines = [f"evermatter_id: {self.ids[path]}", *(f"{key}: {value}" for key, value in front.items())]
        text = "---\n" + "\n".join(lines) + "\n---\n\n" + self.body(title)
        return path, text

    def schema(self) -> dict[str, str]:
        files, folder = super().schema(), f"{self.base}_Schema"
        name = f"{folder}/activation-conventions.yaml"
        kept = files.get(name, "schema_version: 1\nbudgets:\n")
        return files | {name: kept + f"  profile_lexical_floor: {self.rng.choice(('1.0', '2.5'))}\n"}

    def request(self, last: dict | None) -> dict:
        args = super().request(last)
        if self.rng.random() < 0.3:
            args["workspace"] = "northern-corridor"
        return args

    def access(self) -> dict[str, str]:
        """A file that closes folders to writes, in one of the spellings that a person may use."""
        rng = self.rng
        if rng.random() < 0.7:
            return {}
        names = rng.sample(("Patterns", "Research", "Profiles"), rng.randint(1, 2))
        self.closed = [f"/{name}/" for name in names]
        below = "Notes/" if self.nested or rng.random() < 0.5 else ""
        lines = "".join(f"  - {rng.choice((f'{below}{name}/', f'{below}{name}', f'Knowledge Base/{below}{name}'))}\n" for name in names)
        return {f"{self.base}_access.yaml": f"readonly:\n{lines}"}

    def add(self, count: int) -> dict[str, str]:
        made = {}
        for _ in range(count):
            path, text = self.page()
            if not self.shut(path):
                self.pages[path] = made[path] = text
        return made

    def shut(self, path: str) -> bool:
        return any(name in f"/{path}" for name in self.closed)

    def edited(self) -> dict[str, str]:
        """New text for a few of the pages, at their old paths."""
        rng, made = self.rng, {}
        open_ = [path for path in sorted(self.pages) if not self.shut(path)]
        for path in rng.sample(open_, min(len(open_), rng.randint(1, 3))):
            text = self.pages[path]
            pick = rng.random()
            names = re.findall(r"(?m)^- id: (\S+)|\^(\S+)$", text)
            names = [one or other for one, other in names]
            if pick < 0.35 and names:
                text += f"\n## Decision\n- id: later{rng.randint(1, 99)}\n- relations: supersedes: [[#{rng.choice(names)}]]\n\n{self.say()}.\n"
            elif pick < 0.5:
                text = re.sub(r"(?m)^status: .*$", f"status: {rng.choice(('active', 'archived', 'superseded', 'draft'))}", text)
            elif pick < 0.65:
                text = re.sub(r"(?m)^- until: .*$", f"- until: {rng.choice(DAYS)}", text)
            elif pick < 0.75 and "superseded_by" not in text:
                text = text.replace("\n---\n", f'\nsuperseded_by: "{self.link()}"\n---\n', 1)
            elif pick < 0.8 and names:
                # The same words under a new name, and the old name for other words.
                old = re.escape(rng.choice(names))
                text = re.sub(rf"(?m)^- id: {old}$", "- id: fresh", re.sub(rf"\^{old}$", "^fresh", text, flags=re.M))
                text += f"\n- [rule] {self.say()} ^{rng.choice(names)}x\n"
            elif pick < 0.85:
                text = re.sub(r"(?m)^- relations: .*\n", "", text)
            else:
                head, _, _ = text.partition("\n---\n")
                text = f"{head}\n---\n\n" + self.body(self.heading())
            self.pages[path] = made[path] = text
        if len(open_) > 1 and rng.random() < 0.15:
            # A block leaves one page for another.
            one, other = rng.sample(open_, 2)
            if block := re.search(r"(?ms)^## (?:Claim|Decision|Constraint)\n- id: .*?(?=^\S*#|\Z)", self.pages[one]):
                self.pages[one] = made[one] = self.pages[one].replace(block[0], "")
                self.pages[other] = made[other] = f"{self.pages[other]}\n{block[0]}"
        if rng.random() < 0.15:
            made |= self.schema()
        if rng.random() < 0.1:
            made |= {**self.access()}
        return made

    def turn(self) -> str:
        rng = self.rng
        if rng.random() < 0.08:
            return super().turn()
        title = rng.choice(self.titles or ["willow"])
        shape = rng.choice(("What are the {} rules?", "{}", "{} and {}", "What do I prefer for {}", "how do I {} the {}", "why did we decide on {}",
                            "Tell me about {}.", "{} {} {}", "review {}, then {}", "constraints of {}?"))
        return shape.format(*(rng.choice((title, title, title.lower(), title.upper(), self.say(1, 3))) for _ in range(shape.count("{}"))))


async def replaced(client, root: Path, vault: Vault, tally: Tally) -> list[str]:
    """Replace or judge one block through the public tool, which keeps the replacement beside the text."""
    rng = vault.rng
    open_ = [path for path in sorted(vault.pages) if not vault.shut(path)]
    if not open_:
        return []
    path = rng.choice(open_)
    names = [one or other for one, other in re.findall(r"(?m)^- id: (\S+)|\^(\S+)$", vault.pages[path])]
    if not names:
        return []
    asked = {"note": path, "why": "An invented change", "unit": rng.choice(names)}
    if rng.random() < 0.8:
        asked |= {"action": "supersede_observation", "text": f"{vault.say(3, 6)}."}
    else:
        asked |= {"action": "assess_observation", "verdict": rng.choice(("refuted", "confirmed")), "check_by": rng.choice(DAYS)}
    reply = await client.call_tool(*public_call("edit_note", asked), raise_on_error=False)
    said = reply.structured_content or {}
    if reply.is_error or said.get("error"):
        tally.refused_writes[f"edit {str((said.get('error') or {}).get('code') or reply.content)[:60]}"] += 1
        return []
    tally.refused_writes[f"did {asked['action']}"] += 1
    text = await asyncio.to_thread(stored, root, path)
    vault.pages[path] = text.decode() if isinstance(text, bytes) else text
    return [path]


async def hunted(client, engine_client, root: Path, packets: list, vault: Vault, tally: Tally, until: float, rounds: int,  # noqa: F811
                 turns: int) -> None:
    """Ask one engine about a vault that grows, is edited, and loses and renames pages between the requests."""
    last, resident = None, []
    for at in range(rounds):
        if time.monotonic() > until:
            return
        changed: list[str] = []
        if at == 0:
            made = {**vault.schema(), **vault.add(vault.rng.randint(5, 14)), **vault.access()}
            tally.vaults += 1
        elif vault.rng.random() < 0.7:
            made = vault.edited()
        else:
            made = vault.add(vault.rng.randint(1, 3))
        await asyncio.to_thread(seed, root, made)
        if at == 0:
            await asyncio.to_thread(collected, root, vault, tally)
        await settled(root, [path for path in made if path.endswith(".md")])
        if at and vault.rng.random() < 0.4:
            changed = await change(client, vault, tally)
        for _ in range(vault.rng.randint(0, 2)):
            changed += await replaced(client, root, vault, tally)
        await settled(root, [path for path in (*made, *changed) if path in vault.pages])
        await asyncio.to_thread(due_state.reconcile, root)
        await asyncio.to_thread(indexed, root)
        # The same requests again after the change: what an engine keeps too long shows there.
        asked = [args for args in resident if vault.rng.random() < 0.5] + [vault.request(last) for _ in range(turns)]
        resident = vault.rng.sample(asked, min(4, len(asked)))
        for args in asked:
            if time.monotonic() > until:
                return
            packet, served, found = await both(client, engine_client, root, packets, args)
            if packet is None:
                tally.refused["python_error"] += 1
                continue
            tally.asked, last = tally.asked + 1, packet
            if served.status != "served":
                tally.refused[str(served.reason)] += 1
                continue
            tally.served += 1
            for block in ("standing_rules", "positions", "stance", "task_context", "domain_profiles", "skills"):
                held = packet.get(block) or {}
                tally.refused_writes[f"held {block}"] += bool(held.get("items") or held.get("candidates") or held.get("profiles") or held.get("lines"))
            if found:
                tally.found.append({"round": at, "args": args, "difference": found, "pages": dict(vault.pages)})


@ONE
@pytest.mark.parametrize("nested", [True, False], ids=["nested", "root"])
def test_random_standing_facts_and_tasks(engine, tmp_path, monkeypatch, packets, coordinator_url, nested):  # noqa: F811
    """A person asks about rules that were replaced, ended, moved or deleted a moment before. Both sides give one reply."""
    seconds = float(os.environ.get("EVERMATTER_REVIEW_SECONDS", 15))
    start = int(os.environ.get("EVERMATTER_REVIEW_SEED", 4))
    log = os.environ.get("EVERMATTER_REVIEW_LOG")
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if nested else kbdir.Layout.ROOT)
    tally = Tally()
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)

        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", FIRST_NOTE)
                await hunted(client, engine_client, root, packets, Standing(random.Random(start), nested), tally,
                             time.monotonic() + seconds, rounds=40, turns=10)

        readiness.reset()
        try:
            asyncio.run(scenario())
        finally:
            readiness.reset()
            if log:
                with open(log, "a", encoding="utf-8") as out:
                    out.write(json.dumps({"seed": start, "nested": nested, "asked": tally.asked, "served": tally.served,
                                          "changed": tally.changed, "refused": tally.refused, "seen": tally.refused_writes,
                                          "found": tally.found}, ensure_ascii=False) + "\n")
    assert tally.served, tally.refused
    assert not tally.found, (tally.found[0]["args"], tally.found[0]["difference"])


# ---------------------------------------------------------------------------------------------- what no test noticed


@ONE
def test_a_rule_that_was_replaced_by_a_tool_is_not_in_force(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A person changes a rule with `edit_note`. The store keeps the replacement beside the page, and the page's text says
    nothing of it. An engine that reads the text alone tells the old hour as the rule in force."""
    turn = {"turn": "Osier barge hours"}

    async def later(client, root):
        await call(client, "edit_note", {"note": f"{NOTES}/osier-barge-hours.md", "action": "supersede_observation", "unit": "hour",
                                         "text": "The osier barge sails at nine.", "why": "The tide tables changed"})
        return [f"{NOTES}/osier-barge-hours.md"]

    said = told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": page("Osier barge hours", "- [decision] The osier barge sails at six. ^hour")}, turn, later, turn,
    ])
    before, after = same(said)
    assert [item["text"] for item in before["standing_rules"]["items"]] == ["The osier barge sails at six."]
    [rule] = after["standing_rules"]["items"]
    assert (rule["text"], rule["replaced"]["text"]) == ("The osier barge sails at nine.", "The osier barge sails at six.")


@ONE
def test_a_rule_that_another_page_replaced_is_not_told_by_the_engine(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A newer page says that it replaces one rule of an older page. Python tells the old rule no more. The engine leaves the
    request to Python, and must never serve the old rule as one in force."""
    old = page("Withy press", "## Decision\n- id: soak\n\nThe withies soak for two nights.\n\n## Decision\n- id: store\n\nThe press stands dry.")
    new = page("Loft winter", "## Decision\n- id: frost\n- relations: supersedes: [[withy-press#soak]]\n\nThey soak for five nights.")
    turn = {"turn": "Withy press"}
    said = told(engine, tmp_path, monkeypatch, packets, coordinator_url, [{"write": old}, turn, {"write": new}, turn])
    same(said[:1])
    packet, reply, reason = said[1]
    rules = [item["text"] for item in packet["standing_rules"]["items"]]
    assert "The press stands dry." in rules and "The withies soak for two nights." not in rules, rules
    assert reply is None or not difference(packet, reply), (reason, reply["standing_rules"])


@ONE
def test_a_rule_that_names_itself_as_replaced_stays(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A block says by mistake that it replaces itself. It is still the only rule there is."""
    said = told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": page("Tarred rope", "## Decision\n- id: coil\n- relations: supersedes: [[#coil]]\n\nCoil the rope by hand.")},
        {"turn": "Tarred rope"},
    ])
    [packet] = same(said)
    assert [item["text"] for item in packet["standing_rules"]["items"]] == ["Coil the rope by hand."]


@ONE
def test_a_rule_at_the_edge_of_its_day_and_of_its_room(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A rule that asks to be looked at again today is not overdue, one that ends today or ended yesterday is judged as Python
    judges it, and a rule that takes one character more than the block has is named and not shown."""
    today = dt.date.today()
    yesterday, tomorrow = (today + dt.timedelta(days=days) for days in (-1, 1))
    text = "\n\n".join(
        f"## Decision\n- id: {name}{at}\n- {name}: {day}\n\nQuarry rule {name} number {at}."
        for name in ("until", "check_by") for at, day in enumerate((yesterday, today, tomorrow)))
    habits = page("House habits", "\n\n".join(
        f"## Claim\n- id: again{at}\n- check_by: {day}\n\nHabit number {at}." for at, day in enumerate((yesterday, today))), stance="true")
    turn, said = {"turn": "Quarry steps"}, []

    def room(short: int):
        async def limited(client, root):
            whole = sum(len(standing_rules.item_line(item)) + 1 for item in said[0][0]["standing_rules"]["items"])
            await asyncio.to_thread(seed, root, {f"{SCHEMA}/activation-conventions.yaml":
                                                 f"schema_version: 1\nbudgets:\n  standing_rules_max_chars: {whole - short}\n"})
            return []

        return limited

    whole, exact, less = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": habits | page("Quarry steps", text)}, turn, room(0), turn, room(1), turn], said))
    rules = [item["text"] for item in whole["standing_rules"]["items"]]
    assert "Quarry rule until number 0." not in rules and "Quarry rule until number 2." in rules, rules
    assert exact["standing_rules"]["items"] == whole["standing_rules"]["items"]
    assert len(less["standing_rules"]["items"]) == len(rules) - 1
    assert [item.get("review_due") for item in whole["stance"]["items"]] == [yesterday.isoformat(), None]


@ONE
def test_a_profile_that_has_no_room_ends_the_list(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """Three domains bear on a turn and the profile of the second has no room. The third is named too, and not shown as if
    it were the stronger one."""
    domains = {"fern": "Ferns want shade.", "atlas": f"An atlas lies flat {'and dry ' * 60}on its shelf.", "folio": "A folio stands."}
    files = {
        f"{SCHEMA}/source-taxonomy.yaml": "schema_version: 1\ndomains:\n" + "".join(f"  {key}: {{label: {key}}}\n" for key in domains),
        f"{SCHEMA}/activation-conventions.yaml":
            "schema_version: 1\nbudgets:\n  domain_profile_max_chars: 900\n  profiles_max_chars: 500\n"
            "  profile_lexical_floor: 1.0\n",
        f"{SCHEMA}/project-keys.yaml": "projects:\n  northern-corridor:\n    folder: Northern Corridor\n    category: logistics\n"
                                       "    label: Northern corridor\n    domain: [atlas, folio]\n",
    }
    for key, text in domains.items():
        files |= page(f"{key} views", f"- [rule] {text} ^{key}", type="profile", topics=f"[{key}]")
    # A second page says the same words, so the profile does not carry the turn alone.
    files |= page("Fern bed", "Ferns want shade.")
    [packet] = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": files}, {"turn": "Which ferns want shade", "workspace": "northern-corridor"}]))
    block = packet["domain_profiles"]
    assert [entry["domain"] for entry in block["profiles"]] == ["fern"], block
    assert [entry["domain"] for entry in block["omitted"]] == ["atlas", "folio"], block


@ONE
def test_a_rule_ends_when_the_day_turns_under_a_running_engine(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """Nobody writes anything over night. A rule whose last day was yesterday must be gone from the first reply of today."""
    last = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    block = f"- id: gate\n- until: {last}\n\nThe weir gate stays open."
    turn = {"turn": "Weir gate"}

    class Later(dt.date):
        @classmethod
        def today(cls):
            return dt.date.today() + dt.timedelta(days=2)

    async def two_days_on(client, root):
        for module in (standing_rules, stance, positions, domain_profiles):
            monkeypatch.setattr(module, "date", Later)
        monkeypatch.setattr(read_engine_search_state, "datetime", types.SimpleNamespace(**{**vars(dt), "date": Later}))
        return []

    before, after = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": page("Weir gate", f"## Decision\n{block}") | page("Weir views", f"## Claim\n{block}", stance="true")},
        turn, two_days_on, turn]))
    for name in ("standing_rules", "stance"):
        assert [item["text"] for item in before[name]["items"]] == ["The weir gate stays open."], before[name]
        assert not after[name]["items"], after[name]


@ONE
def test_a_page_leads_by_what_it_says_now(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A page gets other words, and a method moves away from it. The engine keeps the words of each page in memory, and must
    lead to the page by its new words and no longer by its old ones."""
    def mallet(method: str, *more: str) -> dict[str, str]:
        return page("Mallet rack", "\n\n".join((f"- [technique] {method} ^way", *more)))

    others = page("Fern bed", "Ferns want shade.") | page("Atlas shelf", "- [technique] Turn the atlas leaves by the corner ^leaf")
    turns = [{"turn": "steam the beech handle slowly"}, {"turn": "soak the ash wedge overnight"}]
    said = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": others | mallet("Steam the beech handle slowly")}, *turns,
        {"write": mallet("Soak the ash wedge overnight")}, *turns,
        {"write": mallet("Oil the rack") | page("Wedge box", "- [technique] Soak the ash wedge overnight ^way")}, *turns,
    ]))
    leads = [[lead["title"] for lead in packet["task_context"]["candidates"]] for packet in said]
    assert leads == [["Mallet rack"], [], [], ["Mallet rack"], [], ["Wedge box"]]


EPISODES = "Knowledge Base/Sources/Episodes"


def recap(name: str, body: str, **fields: str) -> dict[str, str]:
    """The recap of one conversation, a Source that leads like a note."""
    of = uuid.uuid5(uuid.NAMESPACE_URL, name)
    fields = {"type": "source", "source_type": "episode", "captured": "2026-03-02T10:00:00Z", "client": "codex",
              "episode": f"ep-{of.hex}"} | fields
    [text] = page(name, body, **fields).values()
    return {f"{EPISODES}/2026-03-02-{name.lower().replace(' ', '-')}-ep{of.hex[:12]}-20260302t100000000000-{of.hex[:8]}.md": text}


@ONE
def test_a_source_that_was_just_corrected_leads_nowhere(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A person corrects a recap that an answer showed a moment ago. Nothing is written to the old page, so the engine must
    learn elsewhere that its words lead to it no more and count for no other page."""
    turn = {"turn": "At which quay does the lighter moor"}

    async def corrected(client, root):
        receipt = source_corrections.receipt_root(root) / f"{uuid.uuid5(uuid.NAMESPACE_URL, 'Lighter moorings')}.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("{}", encoding="utf-8")
        return await asyncio.to_thread(seed, root, recap("Lighter berths", "The lighter moors at the south quay."))

    before, after = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": recap("Lighter moorings", "The lighter moors at the north quay.") | page("Reed cutter", "It lies at a quay.")},
        turn, corrected, turn,
    ]))
    assert "Lighter moorings" in json.dumps(before) and "Lighter moorings" not in json.dumps(after)
    assert "Lighter berths" in json.dumps(after)


@ONE
def test_the_links_of_a_lead(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A lead lists the pages that it links. A relation that has ended is told as ended and not beside itself as a plain link,
    an open page comes before a closed one, and a line that names a page outside the notes is not quoted."""
    pages = page("Chisel set", (
        "## Claim\n- id: old\n- until: 2020-01-01\n- relations: supports: [[Trellis frame]]\n\nThe set served the [[Trellis frame]].\n\n"
        "See the [[Spindle jig]] that hangs with the [[Harbour diary]].\n\nSee also [[Folio press]] and [[Grindstone]] by the door."))
    pages |= page("Trellis frame", "A frame of larch.") | page("Spindle jig", "A jig of brass.")
    pages |= page("Folio press", "A press of iron.", status="archived") | page("Grindstone", "A stone from the hill.")
    outside = {"Diary/Harbour diary.md": "# Harbour diary\n\nA walk along the quay.\n"}
    [packet] = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": outside | pages}, {"turn": "sharpen the chisel set", "conversation": {"focus": "chisel set"}}]))
    listed = {link["title"]: link for lead in packet["task_context"]["candidates"] if lead["title"] == "Chisel set"
              for link in lead.get("links", ())}
    order = list(listed)
    assert listed["Trellis frame"].get("history") is True, listed
    assert "diary" not in listed["Spindle jig"]["why"], listed
    assert order.index("Grindstone") < order.index("Folio press"), order


@ONE
def test_a_long_chain_of_replaced_notes_ends_at_the_note_in_force(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A plan was replaced sixteen times. The first one still leads to the current one, and one that was replaced more often
    than anyone follows says only that it is no longer current."""
    last = 17
    pages = page(f"Orchard map {last}", "The trees of this year.")
    for at in range(last):
        words = "The quince and the medlar." if at < 2 else "The trees of a year."
        pages |= page(f"Orchard map {at}", words, status="superseded", superseded_by=f'"[[orchard-map-{at + 1}]]"')
    [packet] = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [{"write": pages}, {"turn": "quince and medlar"}]))
    leads = {lead["title"]: lead.get("successor_ref") for lead in packet["task_context"]["candidates"]}
    assert leads["Orchard map 0"] is None and leads["Orchard map 1"], leads


@ONE
def test_a_note_that_is_no_longer_in_force_does_not_come_before_its_source(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A Source leads after the notes that were compiled from it, but only after those that still hold. One of them was
    merged into another note since, so the Source names it by the id that this note answers for."""
    gone = "5d3c1f0a-7b1e-4c57-9f3b-0000000000c3"
    merged = json.dumps([{"id": gone, "title": "Willow splint", "path": "Knowledge Base/Notes/Insights/willow-splint.md", "paths": []}])
    notes = [("Willow basket", {}), ("Willow hurdle", {"status": "archived"}), ("Willow frame", {"merged_from": merged})]
    pages = recap(
        "Willow trial", "Green willow splits, green willow splits.",
        ingested_into=f'["[[willow-hurdle]]", "[[willow-basket]]", "evermatter://memory/{gone}"]',
    )
    [source] = pages
    for name, fields in notes:
        pages |= page(name, "Green willow splits when it is bent at once.", sources=f'["[[{source[:-3]}]]"]', **fields)
    [packet] = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [{"write": pages}, {"turn": "green willow splits"}]))
    leads = [lead["title"] for lead in packet["task_context"]["candidates"]]
    assert leads.index("Willow basket") < leads.index("Willow trial") < leads.index("Willow hurdle"), leads
    assert leads.index("Willow frame") < leads.index("Willow trial"), leads


@ONE
def test_a_block_name_that_belonged_to_another_block_leads_to_no_other_one(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A person moves a rule and a method to another page, and new ones take their old names. Whoever kept the old link means
    the block that moved, so the reply must not give that link for the new one."""
    def named(rule: str, method: str) -> dict[str, str]:
        return page("Rudder shed", f"- [decision] {rule} ^place\n\n- [technique] {method} ^way\n\n- [finding] The shed is long.\n\nThe shed stands by the [[Fern bed]].")

    [shed], [loft] = named("", ""), page("Rudder loft", "")
    turns = [{"turn": "Rudder shed"}, {"turn": "varnish the rudder twice in spring"}]

    async def moved(client, root):
        page_ref = f"evermatter://memory/{uuid.uuid5(uuid.NAMESPACE_URL, 'Rudder shed')}"

        def move(name: str) -> None:
            with principal.library_scope():
                commands.op_observe_memory(root, loft, operation="move", unit_ref=f"{page_ref}#{name}", reason="It belongs there")

        for name in ("place", "way"):
            await asyncio.to_thread(store_media.on_store_thread, root, lambda name=name: move(name))
        return [shed, loft]

    said = same(told(engine, tmp_path, monkeypatch, packets, coordinator_url, [
        {"write": named("The rudder hangs on the north wall.", "Plane the rudder along the grain.")
         | page("Rudder loft", "The loft is over the [[Fern bed]].") | page("Fern bed", "Ferns want shade.")}, *turns, moved,
        {"write": named("The rudder is lent to nobody.", "Varnish the rudder twice in spring.")}, *turns,
    ]))
    old = said[0]["standing_rules"]["items"][0]["ref"]
    assert old.endswith("#place") and old not in json.dumps(said[2]["standing_rules"]), said[2]["standing_rules"]
