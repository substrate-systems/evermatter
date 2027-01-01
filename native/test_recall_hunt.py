"""Compare the read engine's recall with Python's on vaults that a generator writes, and on what it once found.

``PYTHONPATH=tests pytest -p conftest native/test_recall_hunt.py`` runs it. Each test but the last holds one difference
that the engine once had. ``EVERMATTER_HUNT_SECONDS`` and ``EVERMATTER_HUNT_SEED`` give the generator a longer run,
``EVERMATTER_HUNT_PAGES`` larger vaults, and ``EVERMATTER_HUNT_LOG`` a file for what it finds.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from _public_call import public_call  # noqa: E402
from test_managed_collections_migration import loopback_coordinator  # noqa: E402
from test_read_page_parity import call  # noqa: E402
from test_recall_parity import (  # noqa: E402
    at_one_time,
    behind,
    built_engine,  # noqa: F401
    compiled_at,
    difference,
    engine,  # noqa: F401
    engine_recall,
    indexed,
    packets,  # noqa: F401
    published,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    seed,
    store_vault,
    unread,
    warmed,
)
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    due_state,
    episode_nudge,
    init,
    kbdir,
    read_engine_client,
    readiness,
    writer_lease,
)
from evermatter.cli_ops import OpError  # noqa: E402
from evermatter.collection_store import capability  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer  # noqa: E402

pytestmark = pytest.mark.timeout(4000)

# Without one save through the service the engine does not know which writes still wait.
FIRST_NOTE = {"title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
              "content": "Cut blocks of basalt lie in rows.\n\n## Observations\n- [finding] The wall holds #stone"}

# ---------------------------------------------------------------------------------------------- the generator

FIRST = ("Quillon", "Marrow", "Tallow", "Copper", "Sable", "Orrin", "Lantern", "Café", "Cafe\u0301", "Ærø", "Müller",
         "Dov", "Ivory", "North", "Two", "3rd", "O'Hara", "K2", "Zoë", "Þór", "Ελλη", "Мира", "Ňusta", "港口", "İzmir")
SECOND = ("Vantry", "Sled", "Harbour", "Ledger", "Kiln", "Depot", "Gauge", "Bridge's", "Straße", "Node.js", "C++", "A/B",
          "Works Ltd.", "(old)", "& Sons", "rota", "plan", "Winter plan", "Notes", "Schedule", "#4", "Lamp-oil", "ﬁeld",
          "Re-opening", "v2.1", "boxes", "Berries", "status", "Class", "2026-12-31")
WORDS = ("glaze", "kiln", "wick", "paraffin", "soot", "runner", "ice", "shutter", "dusk", "brass", "hinge", "mooring",
         "barge", "the", "a", "of", "and", "is", "with", "not", "for", "depot", "stock", "winter", "schedule", "lamp",
         "oil", "décor", "naïve", "it's", "co-op", "x", "2026", "12.5", "ledger", "harbour", "sled", "coordinator",
         "quarterly", "budget", "crane", "rope", "tide", "weekly", "pending", "open")
DATES = ("2026-12-23", "2026-12-24", "2026-12-22", "2026-12-31", "2027-01-01", "2025-12-31", "2026-02-28", "2024-02-29",
         "2026-09-01", "2020-01-01", "'2026-12-23'", "2026-12-23T00:00:00Z", "2026-12-23T23:59:59+14:00",
         "2026-12-23 10:00:00", "2026-12", "soon", "", "~", "20261223")
STATUSES = ("active",) * 12 + ("superseded", "archived", "draft", "Active", "ACTIVE ", "stale", "deprecated", "on hold",
                               "done", "", "~", "true", "3", "[active]", "completed", "resolved")
CATEGORIES = ("rule", "preference", "decision", "constraint", "finding", "goal", "fact", "technique", "note", "question",
              "fact, preference", "Rule", "operating constraint", "risk", "idea")
KINDS = ("insight",) * 6 + ("note", "note", "research-note", "pattern", "decision", "experiment", "source", "")
OPENERS = ("What are the {} rules?", "Tell me about {}.", "{}", "{}?", "when does {} open", "status of {}", "is {} late",
           "does {}'s {} close", "{} and {}", "{}, {}", "Review {}", "{} vs {}", "compare {} with {}", "Who owns {}?",
           "why did we decide on {}", "What do I prefer for {}", "plan the {} for next week", "{} {}", "“{}”", "\"{}\" note",
           "see ./docs/{}.md", "[[{}]]", "What's the latest on {}?", "How do I {} the {}?", "{}\n- {}\n- {}", "the {}: {}",
           "my brother and {}", "the coordinator of {}", "{} (not {})", "which procedure covers {}", "`{}`", "DON'T {} THE {}")
BACK = ("When is it due?", "Review it", "and that one?", "the second one", "what about them", "Thanks!", "k", "go on",
        "is it raining?", "Draft it", "Update this", "the other", "same again", "What time is it?", "finish that",
        "Summarise it please", "Do both", "Why?", "continue", "leave it there", "Close it.", "ok and the first?")


#: What makes the engine leave a whole vault to Python, so that few vaults hold it.
REFUSED_DATES = frozenset({"2026-12", "20261223"})
PLAIN_STATUSES = frozenset({"active", "superseded", "archived", "draft", "Active", "", "~"})
REFUSED_STATUSES = frozenset({"true", "3", "[active]", "on hold"})


class Vault:
    """The pages of one random vault, and the requests about them. One seed gives one vault."""

    def __init__(self, rng: random.Random, nested: bool) -> None:
        self.rng, self.nested = rng, nested
        self.notes = "Knowledge Base/Notes" if nested else ""
        self.base = "Knowledge Base/" if nested else ""
        self.names: list[str] = []
        self.pages: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self.wild = rng.random() < 0.05
        self.bare = rng.random() < 0.1
        #: How many of the pages say their title in a property. The others have it as a heading alone.
        self.titled = rng.choice((0.2, 0.9))
        self.collections: list[str] = []
        self.closed: list[str] = []
        self.first = FIRST if self.wild else [name for name in FIRST if name not in ("Ελλη", "Мира", "İzmir", "港口")]
        self.dates = DATES if self.wild else [date for date in DATES if date not in REFUSED_DATES]
        self.statuses = STATUSES if self.wild else [status for status in STATUSES if status not in REFUSED_STATUSES]
        #: A page without an id, or with a status that no registry knows, sends every request that reads it to Python.
        self.odd = self.wild or rng.random() < 0.08
        if not self.odd:
            self.statuses = [status for status in self.statuses if status in PLAIN_STATUSES]

    def name(self) -> str:
        rng = self.rng
        if self.names and rng.random() < 0.12:
            return rng.choice(self.names)
        name = f"{rng.choice(self.first)} {rng.choice(SECOND)}"
        if rng.random() < 0.15:
            name += f" {rng.choice(WORDS)}"
        self.names.append(name)
        return name

    def words(self, least: int, most: int) -> str:
        return " ".join(self.rng.choice(WORDS) for _ in range(self.rng.randint(least, most)))

    def link(self) -> str:
        rng = self.rng
        if self.pages and rng.random() < 0.85:
            path = rng.choice(list(self.pages))
            shapes = [path[:-3], path, Path(path).stem, f"{Path(path).stem}|{self.words(1, 2)}", f"{path[:-3]}#Summary"]
            if path in self.ids:
                shapes.append(f"evermatter://memory/{self.ids[path]}")
            return f"[[{rng.choice(shapes)}]]"
        return f"[[{rng.choice(self.names) if self.names else 'Lost page'}]]"

    def unit(self) -> str:
        rng = self.rng
        text = self.words(3, 14)
        if rng.random() < 0.3 and self.names:
            text = f"{rng.choice(self.names)} {text}"
        if rng.random() < 0.05:
            text = text + " " + "and so on " * 60
        tail = rng.choice(("", "", f" ({rng.choice(DATES[:9])})", f" #{rng.choice(WORDS[:12])}"))
        anchor = rng.choice(("", f" ^u{rng.randint(1, 9)}", f" ^a-{rng.randint(1, 99)}"))
        return f"- [{rng.choice(CATEGORIES)}] {text}{tail}{anchor}"

    def claim(self) -> str:
        rng = self.rng
        fields = [f"- id: c{rng.randint(1, 9)}"]
        if rng.random() < 0.5:
            fields.append(f"- until: {rng.choice(DATES[:10])}")
        if rng.random() < 0.5:
            fields.append(f"- check_by: {rng.choice(DATES[:10])}")
        if rng.random() < 0.4:
            fields.append(f"- category: {rng.choice(CATEGORIES[:10])}")
        if rng.random() < 0.3:
            page = Path(rng.choice(list(self.pages))).stem if self.pages and rng.random() < 0.15 else ""
            fields.append(f"- relations: supersedes: [[{page}#{rng.choice(('u', '^u', 'c'))}{rng.randint(1, 9)}]]")
        if rng.random() < 0.3:
            fields.append(f"- as_of: {rng.choice(DATES[:10])}")
            if rng.random() < 0.3:
                fields.append(f"- as_of_precision: {rng.choice(('day', 'month', 'year'))}")
        if rng.random() < 0.15:
            fields.append(f"- until_precision: {rng.choice(('day', 'month', 'year'))}")
        if rng.random() < 0.15:
            fields.append(f"- context: said by {rng.choice(FIRST[:8])}, due 2026-12-24, 2026-11-02")
        heading = rng.choice(("Claim", "Constraint", "Decision", "Rule", "Preference"))
        return f"## {heading}\n" + "\n".join(fields) + f"\n\n{self.words(4, 12).capitalize()}.\n"

    def body(self, title: str) -> str:
        rng = self.rng
        parts = [f"# {title}"] if not self.bare or rng.random() < 0.8 else []
        if rng.random() < 0.7:
            parts.append(f"## Summary\n\n{self.words(4, 20).capitalize()}. See {self.link()}.")
        for _ in range(rng.randint(0, 3)):
            parts.append(rng.choice((
                lambda: "\n".join(self.unit() for _ in range(rng.randint(1, 6))),
                self.claim,
                lambda: f"{self.words(5, 30)} {self.link()} {self.words(1, 5)}",
                lambda: "## Relations\n\n" + "\n".join(
                    f"- {rng.choice(('supports', 'contradicts', 'links_to', 'derived_from', 'part_of', 'supersedes', *(('mitigates',) if self.odd else ())))} {self.link()}"
                    for _ in range(rng.randint(1, 4))),
                lambda: f"## Open questions\n\n{self.words(3, 9)}?",
                lambda: f"```\n{self.unit()}\n```",
                lambda: f"## Procedure: {self.words(2, 4)}\n\n1. {self.words(3, 6)}\n2. {self.words(3, 6)}",
            ))())
        return "\n\n".join(parts) + rng.choice(("\n", "", "\n\n\n"))

    def scalar(self, text: str) -> str:
        return self.rng.choice((json.dumps(text, ensure_ascii=False), "'" + text.replace("'", "''") + "'", f">-\n  {text}"))

    def page(self) -> tuple[str, str]:
        rng = self.rng
        title, kind = self.name(), rng.choice(KINDS)
        front: dict[str, str] = {}
        if kind:
            front["type"] = kind
        if rng.random() < 0.95:
            front["status"] = rng.choice(self.statuses)
        if rng.random() < 0.85:
            front["updated"] = rng.choice(self.dates)
        folder = rng.choice(("Insights", "Insights", "Patterns", "Journal", "Research"))
        folder = f"{self.notes}/{folder}" if self.nested else folder
        place = rng.random()
        if place < 0.12:
            folder, front["type"], front["entity_type"] = f"{self.base}Entities/People", "entity", "person"
            if rng.random() < 0.5:
                front["relationship"] = rng.choice(("brother", "coordinator", "colleague", "wife", "friend", "Sister"))
        elif place < 0.2:
            folder, front["type"], front["entity_type"] = f"{self.base}Entities/Organizations", "entity", "organization"
        elif place < 0.38:
            folder = f"{self.base}{rng.choice(('Products', 'Systems', 'Projects'))}"
            front["type"] = "note"
            if rng.random() < 0.6:
                # Without a status, such a page takes its state from the notes that it is linked with.
                front.pop("status", None)
        elif place < 0.44:
            folder, front["type"] = f"{self.base}Notes/Profiles", "profile"
        elif place < 0.5:
            folder, front["type"] = f"{self.base}Sources/Research", "source"
            front["source_type"] = "research"
            for key, chance in (("ingested_into", 0.7), ("supersedes", 0.2)):
                if rng.random() < chance:
                    link = self.link()
                    front[key] = rng.choice((f'"{link}"', f'["{link}"]', link)) if key == "ingested_into" else f'"{link}"'
        elif place < 0.56:
            slug = f"{rng.choice(WORDS[:12])}-{rng.randint(1, 9)}"
            folder, front["type"] = f"{self.base}Skills/{slug}", "procedure"
            front |= {"name": slug, "description": self.scalar(f"Use when the {self.words(3, 9)}.")}
            for key, chance in (("disable-model-invocation", 0.15), ("user-invocable", 0.15)):
                if rng.random() < chance:
                    front[key] = rng.choice(("true", "false"))
            if rng.random() < 0.4:
                front["when_to_use"] = self.scalar(f"{self.words(3, 30)}. {self.words(1, 3)}")
        elif place < 0.6:
            hour = rng.randint(0, 23)
            folder, front["type"], front["source_type"] = f"{self.base}Sources/Episodes", "source", "episode"
            front |= {"captured": f"2026-12-2{rng.randint(0, 3)}T{hour:02}:00:00Z", "client": "codex",
                      "episode": f"ep-{rng.randint(0, 3):032x}"}
        for key, chance, value in (
            ("title", self.titled, lambda: self.scalar(title if rng.random() < 0.8 else self.name())),
            ("aliases", 0.3, lambda: rng.choice((json.dumps([self.name(), rng.choice(WORDS)], ensure_ascii=False),
                                                 self.scalar(self.name()), "[]", "~", "[3, true, 2026-01-02]"))),
            ("tags", 0.25, lambda: rng.choice(("[hub]", "[ops, lamp]", "[Hub, '']", "[]", "ops lamp", "hub"))),
            ("topics", 0.3, lambda: rng.choice(("[ops]", "[games]", "[media, music]", "games", "[unknown-topic]", "[]"))),
            ("summary", 0.3, lambda: self.scalar(self.words(3, 40))),
            ("stance", 0.1, lambda: rng.choice(("true", "true", "'yes'", "false", "yes"))),
            ("superseded_by", 0.12, lambda: f'"{self.link()}"' if rng.random() < 0.7 else f'["{self.link()}"]'),
            ("sources", 0.25, lambda: f'["{self.link()}", "{self.link()}"]'),
            ("project", 0.15, lambda: rng.choice(("northern-corridor", "Northern Corridor", "elsewhere", "[northern-corridor]"))),
            ("state", 0.08, lambda: rng.choice(("open", "3", "true", self.scalar(self.words(20, 60)), self.scalar(self.link()),
                                              *(("2 of 3", "1.5", "2026-12-01") if self.odd else ())))),
            ("current_state", 0.08, lambda: self.scalar(self.words(2, 8))),
            ("current_page", 0.04 if self.odd else 0, lambda: f'"{self.link()}"'),
            ("due", 0.05, lambda: rng.choice(self.dates)),
            ("created", 0.2, lambda: rng.choice(self.dates)),
        ):
            if rng.random() < chance:
                front[key] = value()
        stem = rng.choice((title, title.lower().replace(" ", "-"))).replace("/", "-").replace("#", "").replace("|", "")
        stem = "SKILL" if "/Skills/" in f"/{folder}" else stem.strip(". ")
        path = f"{folder}/{stem}.md"
        lines = [f"{key}: {value}" for key, value in front.items()]
        if rng.random() < (0.6 if self.odd else 0.97) or path in self.ids:
            self.ids[path] = self.ids.get(path) or str(uuid.UUID(int=rng.getrandbits(128), version=4))
            lines.insert(0, f"evermatter_id: {self.ids[path]}")
        if rng.random() < 0.1:
            rng.shuffle(lines)
        text = "---\n" + "\n".join(lines) + "\n---\n\n" + self.body(title)
        if rng.random() < 0.03:
            text = self.body(title)
            self.ids.pop(path, None)
        if rng.random() < 0.07:
            text = text.replace("\n", "\r\n")
        return path, text

    def add(self, count: int) -> dict[str, str]:
        made = {}
        for _ in range(count):
            path, text = self.page()
            if any(path.startswith(f"{self.base}{folder}") for folder in self.closed):
                continue
            self.pages[path] = made[path] = text
        return made

    def schema(self) -> dict[str, str]:
        rng, folder = self.rng, f"{self.base}_Schema"
        files = {f"{folder}/project-keys.yaml":
                 "projects:\n  northern-corridor:\n    folder: Northern Corridor\n    category: logistics\n"
                 "    label: Northern corridor\n    domain: [games, music]\n"}
        if rng.random() < 0.7:
            files[f"{folder}/source-taxonomy.yaml"] = (
                "schema_version: 1\ndomains:\n  media: {label: Media}\n  games: {label: Games, parent: media}\n"
                "  music: {label: Music, parent: media}\n  ops: {label: Ops}\n")
        if rng.random() < 0.5:
            budgets = {name: rng.choice((40, 200, 700, 1400)) for name in (
                "domain_profile_max_chars", "profiles_max_chars", "positions_max_chars", "domain_registers_max_chars",
                "stance_max_chars", "standing_rules_max_chars", "skills_max_chars", "skill_summary_max_chars",
                "skills_turn_max_chars", "skills_names_max_chars", "records_max_chars") if rng.random() < 0.4}
            if budgets.get("skill_summary_max_chars", 40) > 1000:
                budgets["skill_summary_max_chars"] = 60
            if budgets:
                files[f"{folder}/activation-conventions.yaml"] = "schema_version: 1\nbudgets:\n" + "".join(
                    f"  {name}: {value}\n" for name, value in budgets.items())
        return files

    def access(self) -> dict[str, str]:
        """A file that closes a folder to writes. One that hides a folder leaves the whole vault to Python (`governance`)."""
        rng = self.rng
        if rng.random() < 0.75:
            return {}
        below = "Notes/" if self.nested else ""
        folders = "".join(f"  - {below}{name}/\n" for name in rng.sample(("Patterns", "Journal", "Research"), rng.randint(1, 2)))
        self.closed = [line[4:] for line in folders.splitlines()]
        return {f"{self.base}_access.yaml": f"readonly:\n{folders}"}

    def records(self) -> list[dict]:
        """The calls that create a few collections with their rows."""
        rng, calls = self.rng, []
        for at in range(rng.choice((0, 0, 1, 2, 3))):
            title = self.name()
            # A folder with a letter beyond ASCII sends every request to Python.
            shown = title if self.odd else title.encode("ascii", "ignore").decode() or "Lamp night"
            path = f"{self.base}Records/{shown.replace('/', '-').replace('#', '').replace('|', '').strip('. ')} {at}/_collection.md"
            extra = f"description: {self.scalar(self.words(3, 30))}\n" if rng.random() < 0.6 else ""
            extra += f"aliases: {json.dumps([self.name()], ensure_ascii=False)}\n" if rng.random() < 0.4 else ""
            extra += rng.choice(("", "status: archived\n", "topics: [ops]\n", "tags: [lamp]\n"))
            claims = f"claims:\n  terms: [{self.words(1, 2)}, {self.words(2, 3)}]\n  tags: [{rng.choice(WORDS[:12])}]\n" if rng.random() < 0.7 else ""
            manifest = (
                f"---\ntype: collection\nexomem_id: {uuid.UUID(int=rng.getrandbits(128), version=4)}\ntitle: {json.dumps(title, ensure_ascii=False)}\n"
                f"semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n{extra}"
                "storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\nitem_schema:\n  natural_key: [night]\n  fields:\n"
                f"    night: {{type: date, required: true}}\n    keeper: {{type: string}}\n    fuel: {{type: number}}\n{claims}---\n\n{self.words(3, 12)}.\n")
            calls.append({"action": "create", "manifest_path": path, "manifest_text": manifest})
            for day in range(rng.randint(0, 5)):
                calls.append({"action": "append", "collection": path, "item": {
                    "night": f"2026-12-{day + 10}", "keeper": rng.choice((self.name(), self.words(1, 3), self.link())), "fuel": rng.randint(0, 99)}})
        return calls

    def turn(self) -> str:
        rng = self.rng
        if rng.random() < 0.18:
            return rng.choice(BACK)
        shape = rng.choice(OPENERS)
        if self.collections and rng.random() < 0.1:
            return rng.choice((rng.choice(self.collections), f"How much {rng.choice(WORDS)} did the {rng.choice(self.collections)} hold?"))

        def thing() -> str:
            pick = rng.random()
            if pick < 0.65 and self.names:
                name = rng.choice(self.names)
                return rng.choice((name, name.lower(), name.upper(), name.split()[0], name.split()[-1], f"{name}s", f"{name}'s"))
            if pick < 0.75 and self.pages:
                page = rng.choice(list(self.pages))
                return rng.choice((page, Path(page).stem, page[:-3]))
            if pick < 0.9 and self.pages:
                said = rng.choice(list(self.pages.values())).replace("\r", "").split("\n")
                return rng.choice([line for line in said if len(line) > 4] or ["lamp"])[:rng.choice((30, 80, 300))]
            return self.words(1, 6)

        turn = shape.format(*(thing() for _ in range(shape.count("{}"))))
        if rng.random() < 0.05:
            turn = f"{turn} " + self.words(80, 400)
        if rng.random() < 0.05:
            turn = rng.choice((" ", "\t", "\n")) + turn + rng.choice(("  ", "\r\n", "\u00a0", "…"))
        return turn

    def request(self, last: dict | None) -> dict:
        rng = self.rng
        args: dict = {"turn": self.turn() if rng.random() < 0.97 else rng.choice(("", " "))}
        if rng.random() < 0.35:
            args["max_chars"] = rng.choice((500, 600, 800, 1200, 1600, 2500, 4000, 8000, rng.randint(400, 9000)))
        if rng.random() < 0.4 and args["turn"].strip():
            conversation: dict = {}
            if rng.random() < 0.6:
                conversation["focus"] = self.turn()
            if rng.random() < 0.6:
                conversation["recent"] = [{"role": rng.choice(("user", "user", "assistant")), "text": self.turn()}
                                          for _ in range(rng.randint(1, 5))]
            if rng.random() < 0.3 and self.pages:
                conversation["refs"] = [rng.choice(list(self.pages)) for _ in range(rng.randint(1, 3))]
            if conversation:
                args["conversation"] = conversation
                if rng.random() < 0.2:
                    args["trigger"] = "task_refresh"
        if rng.random() < 0.25:
            args["workspace"] = rng.choice(("northern-corridor", "Northern-Corridor", "Northern Corridor", "elsewhere", ""))
        if rng.random() < 0.25 and last and isinstance(last.get("continuity"), str):
            args["continuity"] = last["continuity"]
        if rng.random() < 0.1:
            args["native_skills"] = [rng.choice(list(self.pages)).split("/")[-2] if self.pages else "x", " lamp "]
        if rng.random() < 0.1:
            args["client"], args["session"] = "codex", f"ep-{rng.randint(0, 3):032x}"
        if rng.random() < 0.05:
            args["initiator"] = rng.choice(("Claude  Code", "x" * 90, "é", " "))
        if rng.random() < 0.05:
            args["response_detail"] = "full"
        if rng.random() < 0.05:
            args["repositories"] = ["https://github.com/invented-owner/invented-depot"]
        return args


class Tally:
    def __init__(self) -> None:
        self.vaults = self.asked = self.served = 0
        self.changed = 0
        self.refused: Counter[str] = Counter()
        self.refused_writes: Counter[str] = Counter()
        self.found: list[dict] = []
        self.slowest = 0.0


async def compared(client, engine_client, root: Path, packets: list, args: dict):  # noqa: F811
    """Python's packet, the engine's reply, and the seconds that the engine took, each asked again while a pass runs."""
    for _ in range(12):
        packets.clear()
        await asyncio.to_thread(warmed, root)
        episode_nudge.reset_state()
        reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
        if reply.is_error or not packets:
            return None, None, 0.0
        packet = packets[-1]["packet"]
        if "request_budget" in packet:
            await asyncio.sleep(0.2)
            continue
        started = time.perf_counter()
        served = await asyncio.to_thread(engine_recall, engine_client, root, args)
        took = time.perf_counter() - started
        if served.reason == "warming":
            await asyncio.sleep(0.1)
        elif behind(served):
            await asyncio.sleep(0.3)
            await asyncio.to_thread(indexed, root)
        elif served.reason == "due_state_behind":
            await asyncio.to_thread(due_state.reconcile, root)
        elif served.reason == "due_rows_late":
            await asyncio.sleep(0.2)
        elif served.status == "served" and unread(packet) - unread(served.reply):
            await asyncio.sleep(0.3)
        else:
            break
    return packet, served, took


def collected(root: Path, vault: Vault, tally: Tally) -> None:
    """Create the vault's collections through the service's own writer, as `test_recall_parity.register` does."""
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "record_memory")
    created = []
    for args in vault.records():
        try:
            with request_scope(owner_principal(surface="mcp")), library_scope():
                reply = writer_lease.invoke_command(command, root, why="An invented night", **args)
        except OpError as error:
            reply = {"error": str(error)}
        if reply.get("error"):
            tally.refused_writes[str(reply["error"])[:60]] += 1
        elif args["action"] == "create":
            created.append(args["manifest_path"])
    if created:
        published(root)
        importer.Importer(root).import_paths(created)
        vault.collections = [Path(path).parent.name[:-2] for path in created]


async def change(client, vault: Vault, tally: Tally) -> list[str]:
    """Move or delete a page through the public tools. A refusal is an answer too."""
    path = vault.rng.choice(list(vault.pages))
    if vault.rng.random() < 0.5:
        operation = {"operation": "delete", "path": path, "confirm": True, "force_orphan": True, "force_superseded": True}
        moved = None
    else:
        moved = str(Path(path).with_name(f"{vault.name().replace('/', '-').replace('#', '').strip('. ')}.md"))
        operation = {"operation": "move", "old_path": path, "new_path": moved, "update_wikilinks": vault.rng.random() < 0.5}
    reply = await client.call_tool(*public_call("manage_memory_file", operation), raise_on_error=False)
    said = reply.structured_content or {}
    if reply.is_error or said.get("error"):
        tally.refused_writes[str(said.get("error") or reply.content)[:60]] += 1
        return []
    tally.changed += 1
    text = vault.pages.pop(path)
    if moved:
        vault.pages[moved] = text
        return [moved]
    return []


async def hunt(client, engine_client, root: Path, packets: list, vault: Vault, tally: Tally, until: float,  # noqa: F811
               rounds: int, turns: int) -> None:
    most = int(os.environ.get("EVERMATTER_HUNT_PAGES", 14))
    for at in range(rounds):
        # The file that closes a folder comes last: no page can be written there after it.
        made = {**(vault.schema() if at == 0 else {}), **vault.add(vault.rng.randint(4, most)), **(vault.access() if at == 0 else {})}
        tally.vaults += 1
        changed = []
        await asyncio.to_thread(seed, root, made)
        if at == 0:
            await asyncio.to_thread(collected, root, vault, tally)
        await settled(root, [path for path in made if path.endswith(".md")])
        for _ in range(vault.rng.randint(0, 3) if at else 0):
            changed += await change(client, vault, tally)
        await settled(root, [path for path in (*made, *changed) if path in vault.pages])
        await asyncio.to_thread(due_state.reconcile, root)
        await asyncio.to_thread(indexed, root)
        last = None
        for _ in range(turns):
            if time.monotonic() > until:
                return
            args = vault.request(last)
            packet, served, took = await compared(client, engine_client, root, packets, args)
            if packet is None:
                tally.refused["python_error"] += 1
                continue
            tally.asked += 1
            last = packet
            if served.status != "served":
                tally.refused[str(served.reason)] += 1
                continue
            tally.served += 1
            tally.slowest = max(tally.slowest, took)
            found = difference(packet, at_one_time(packet, served.reply))
            for _ in range(2):
                # Python leaves out what a busy process has not built yet. Only a difference that stays counts.
                if not found:
                    break
                packet, served, _took = await compared(client, engine_client, root, packets, args)
                found = served and served.status == "served" and difference(packet, at_one_time(packet, served.reply))
            if found:
                tally.found.append({"round": at, "args": args, "difference": found, "pages": dict(vault.pages)})


@pytest.fixture
def coordinator_url(tmp_path):
    with loopback_coordinator(tmp_path) as url:
        yield url


def told(engine, tmp_path, monkeypatch, packets, url: str, pages: dict[str, str], args: dict,  # noqa: F811
         records: tuple[str, ...] = ()) -> tuple[dict, dict]:
    """Python's packet and the engine's for one request on a vault of these pages and collections."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)
    with store_vault(tmp_path, monkeypatch, url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)

        class Given:
            collections: list[str] = []

            def records(self) -> list[dict]:
                return [{"action": "create", "manifest_path": f"Knowledge Base/Records/Night {at}/_collection.md",
                         "manifest_text": text} for at, text in enumerate(records)]

        async def scenario() -> tuple[dict, dict]:
            async with serving() as client:
                await call(client, "create_note", FIRST_NOTE)
                await asyncio.to_thread(seed, root, pages)
                if records:
                    tally = Tally()
                    await asyncio.to_thread(collected, root, Given(), tally)
                    assert not tally.refused_writes
                await settled(root, list(pages))
                await asyncio.to_thread(due_state.reconcile, root)
                await asyncio.to_thread(indexed, root)
                for _ in range(3):
                    packet, served, _took = await compared(client, engine_client, root, packets, args)
                    assert served.status == "served", served.reason
                    reply = at_one_time(packet, served.reply)
                    if not difference(packet, reply):
                        break
                return packet, reply

        readiness.reset()
        try:
            return asyncio.run(scenario())
        finally:
            readiness.reset()


def page(at: int, title: str, body: str, kind: str = "insight") -> str:
    return (f"---\nevermatter_id: 2eab97f1-5f25-4bb5-a6ec-1606b0ee{at:04d}\ntype: {kind}\nstatus: active\ntitle: {title}\n---\n\n"
            f"# {title}\n\n{body}\n")


def collection(title: str, claims: str = "") -> str:
    return (f"---\ntype: collection\nexomem_id: 82a6765e-5a54-443e-8605-3b106f4a2cc0\ntitle: {title}\nsemantic_profile: records\n"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\ndescription: What the carter brings.\nstorage:\n"
            "  strategy: sqlite\n  source: Items\n  format_version: 1\nitem_schema:\n  natural_key:\n  - night\n  fields:\n    night:\n"
            f"      type: date\n      required: true\n{claims}---\n\nThe carter brings tallow.\n")


def reached(packet: dict) -> list[tuple[str, str]]:
    """The title and the match of each entry in the turn's slice."""
    return [(item["title"], item["match"]) for item in packet["turn_slice"]["items"]]


def states(packet: dict, title: str) -> set[str]:
    """What the packet says of the state of the entry with this title, wherever it stands."""
    found, left = set(), [packet]
    while left:
        value = left.pop()
        if isinstance(value, dict):
            if value.get("title") == title and isinstance(value.get("state"), dict):
                found.add(value["state"]["statement"])
            left += value.values()
        elif isinstance(value, list):
            left += value
    return found


def after(turn: str, message: str) -> dict:
    return {"turn": turn, "conversation": {"recent": [{"role": "user", "text": message}]}}


ONE = pytest.mark.parametrize("engine", [1 << 30], indirect=True)


@ONE
def test_the_newest_note_is_the_state_though_it_has_no_title_property(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A newer note says that the Marrow depot is closed, and it has its title only as a heading. The engine passed over it
    and told a person who asked that the latest note is "Depot opens at eight"."""
    note = "---\ntype: insight\nstatus: active\n{}updated: {}\n---\n\n# {}\n\nAbout [[Products/marrow-depot]].\n"
    pages = {
        "Knowledge Base/Products/marrow-depot.md": "---\ntype: note\ntitle: Marrow depot\n---\n\n# Marrow depot\n\nThe depot by the harbour.\n",
        "Knowledge Base/Notes/Insights/depot-opens-at-eight.md": note.format("title: Depot opens at eight\n", "2026-01-05", "Depot opens at eight"),
        "Knowledge Base/Notes/Insights/depot-is-closed.md": note.format("", "2026-12-20", "Depot is closed"),
    }
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Marrow depot"})
    assert states(packet, "Marrow depot") == {"latest active note: Depot is closed"}
    assert states(reply, "Marrow depot") == states(packet, "Marrow depot")


@ONE
def test_a_note_without_front_matter_is_a_state_too(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """The only note about the Copper lamp is plain Markdown without front matter. Python names it as the lamp's latest
    note. The engine said nothing of any state, as if nothing were known of the lamp."""
    pages = {
        "Knowledge Base/Products/copper-lamp.md": "---\ntype: note\ntitle: Copper lamp\n---\n\n# Copper lamp\n\nIt hangs by the door.\n",
        "Knowledge Base/Notes/Insights/lamp-is-cracked.md": "# Lamp is cracked\n\nAbout [[Products/copper-lamp]].\n",
    }
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Copper lamp"})
    assert states(packet, "Copper lamp") == {"latest active note: Lamp is cracked"}
    assert states(reply, "Copper lamp") == states(packet, "Copper lamp")


@ONE
@pytest.mark.parametrize("tags", ["hub", "[2026, kiln]"])
def test_a_page_with_its_tag_as_plain_text_keeps_its_rules_in_force(engine, tmp_path, monkeypatch, packets, coordinator_url, tags):  # noqa: F811
    """The page on the Tallow kiln holds a decision and a preference. Its front matter says `tags: hub` and not
    `tags: [hub]`, so it is no hub, and Python serves both. The engine took it for a hub and said that there is none. It
    refused the page when a tag was a number."""
    pages = {"Knowledge Base/Notes/Insights/tallow-kiln.md": (
        "---\nevermatter_id: 2eab97f1-5f25-4bb5-a6ec-1606b0ee0950\ntype: insight\nstatus: active\ntags: " + tags + "\n"
        "title: Tallow kiln schedule\n---\n\n# Tallow kiln schedule\n\n"
        "- [decision] The kiln fires on Mondays ^monday\n- [preference] A slow candle suits the kiln ^candle\n"
    )}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Tallow kiln schedule"})
    held = {block: len(packet[block]["items"]) for block in ("standing_rules", "positions")}
    assert held == {"standing_rules": 1, "positions": 1}
    assert {block: len(reply[block]["items"]) for block in held} == held


@ONE
def test_a_rule_on_a_page_without_front_matter_stops_no_recall(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """Two plain Markdown files and a page without a type hold a decision. Python reads no rule from them. The engine
    handed every recall of such a vault back."""
    rule = "- [decision] The osier barge sails on {day} ^{name}\n"
    pages = {
        "Knowledge Base/Notes/Insights/osier-barge.md": page(951, "Osier barge", rule.format(day="Tuesday", name="tuesday")),
        "Knowledge Base/Notes/Insights/osier-list.md": "# Osier list\n\n" + rule.format(day="Friday", name="friday"),
        "Knowledge Base/Entities/osier-crew.md": "# Osier crew\n\n" + rule.format(day="Sunday", name="sunday"),
        "Knowledge Base/Notes/Insights/osier-log.md": "---\nstatus: active\ntitle: Osier log\n---\n\n# Osier log\n\n"
        + rule.format(day="Monday", name="monday"),
    }
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Osier barge"})
    assert [item["text"] for item in packet["standing_rules"]["items"]] == ["The osier barge sails on Tuesday"]
    assert reply["standing_rules"] == packet["standing_rules"]


@ONE
def test_a_block_that_adds_to_a_rule_of_another_page_replaces_nothing(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A block names a decision of another page and says that it refines it. Python keeps the decision in force. The engine
    could not read what such a block says, and answered no recall that reads the decision."""
    pages = {
        "Knowledge Base/Notes/Insights/withy-press.md": page(
            952, "Withy press", "## Decision\n- id: soak\n\nThe withies soak for two nights.\n"),
        "Knowledge Base/Notes/Insights/withy-winter.md": page(
            953, "Withy winter", "## Claim\n- id: frost\n- relations: refines: [[withy-press#soak]]\n\nIn frost it takes three.\n"),
    }
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Withy press"})
    assert [item["text"] for item in packet["standing_rules"]["items"]] == ["The withies soak for two nights."]
    assert reply["standing_rules"] == packet["standing_rules"]


@ONE
def test_a_method_beside_a_block_that_replaces_one_of_another_page(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """The page on the Hazel rake holds a technique, and a block that replaces a block of another page. Both sides follow
    that link and serve the packet whole."""
    pages = {
        "Knowledge Base/Notes/Insights/hazel-rake.md": page(954, "Hazel rake", (
            "- [technique] Steam the tines before they bend ^steam\n\n"
            "## Claim\n- id: bend\n- relations: supersedes: [[hazel-old#cold]]\n\nA cold tine breaks.\n")),
        "Knowledge Base/Notes/Insights/hazel-old.md": page(955, "Hazel old", "## Claim\n- id: cold\n\nA tine bends cold.\n"),
    }
    packet, _reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Hazel rake"})
    assert "could not be read" not in json.dumps(packet)


@ONE
def test_a_follow_up_is_about_the_page_that_was_named_and_not_its_neighbour(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A person asks what the Tallow works ledger says, and then "Draft it". Python goes on with the ledger. The engine
    offered the Tallow works beside it as an open question, only because the two pages are linked."""
    pages = {
        "Knowledge Base/Products/tallow-works.md": page(1, "Tallow works", "Candles are poured here.", "note"),
        "Knowledge Base/Products/tallow-works-ledger.md": page(2, "Tallow works ledger", "The costs of the [[Products/tallow-works]].", "note"),
    }
    args = after("Draft it", "What does the Tallow works ledger say?")
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, args)
    assert reached(packet) == [("Tallow works ledger", "partial")]
    assert reached(reply) == reached(packet)


@ONE
def test_a_question_word_in_an_earlier_message_does_not_name_a_collection(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """The earlier message shares two words with the collection's title and asks "how much". To Python the message names
    nothing for sure, so "Draft it" is about nothing known. The engine counted the question word as evidence and said
    that the turn is about the collection."""
    args = after("Draft it", "How much is in the store of marrow?")
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, {}, args, (collection("Marrow store"),))
    assert reached(packet) == []
    assert reached(reply) == reached(packet)


@ONE
def test_a_refresh_finds_a_collection_by_its_short_name(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """An agent refreshes its task on "the Marrow", which is the collection "Marrow (old)". Python finds the collection
    and reads its rows. The engine said that the turn reached nothing."""
    args = {"turn": "late", "trigger": "task_refresh", "conversation": {"focus": "How full is the Marrow?"}}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, {}, args, (collection("Marrow (old)"),))
    assert reached(packet) == [("Marrow (old)", "resolved")]
    assert reached(reply) == reached(packet)


@ONE
def test_a_vault_with_a_collection_lists_the_same_pages_for_a_title(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """Seven notes are titled "Tallow press", and the reply has room for three. In a vault that holds a collection, Python
    counts the words of other pages than in one without. The engine did not, and showed other notes in another order."""
    bodies = {
        "Insights/tallow-press": "It stands in the yard and was bought from a chandler who had no room for it.",
        "Patterns/tallow-press": "Press the tallow twice in the press.",
        "Journal/tallow-press": "Tallow is dear; tallow is soft.",
        "Research/tallow-press": "The press creaks when the press is cold and the press wants grease.",
        "Insights/tallow-press-0": "Tallow is dear; tallow is soft.",
        "Insights/tallow-press-1": "The press creaks when the press is cold and the press wants grease.",
        "Insights/tallow-press-2": "Tallow from the north is white, tallow from the south is yellow, and the carter mixes both in the "
                                   "yard before the winter comes and the road is closed.",
    }
    pages = {f"Knowledge Base/Notes/{name}.md": page(at, "Tallow press", body) for at, (name, body) in enumerate(bodies.items())}
    pages |= {f"Knowledge Base/Notes/Insights/pine-{at}.md": page(20 + at, f"Pine {at}", "Resin runs down the tree.") for at in range(3)}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "the tallow press"},
                         (collection("Candle deliveries"),))
    paths = [item["path"] for item in packet["turn_slice"]["items"]]
    assert len(paths) == 3
    assert [item["path"] for item in reply["turn_slice"]["items"]] == paths


@ONE
def test_a_page_named_in_part_is_found_by_the_words_that_sources_say_too(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A turn says half of a page's name and two words that nine pages hold. It means the page only when that is one of the
    eight best. The sources say "wick" on every page, so the word tells Python little, and the page that says "tallow" often
    comes first. In a vault with a collection the engine left the sources out of the count, ranked the page ninth, and did
    not know what the turn meant."""
    products = "Knowledge Base/Products"
    pages = {f"{products}/amber-quillon.md": page(1, "Amber Quillon", "Tallow, tallow, tallow, tallow and wick.", "note")}
    pages |= {f"{products}/gate-{at}.md": page(at, f"Gate {at}", "Amber, amber: wick, wick, wick, wick and tallow.", "note")
              for at in range(10, 18)}
    pages |= {f"Knowledge Base/Sources/Research/log-{at}.md": page(at, f"Log {at}", "The wick burns low.", "source")
              for at in range(20, 36)}
    pages |= {f"Knowledge Base/Notes/Insights/stock-{at}.md": page(at, f"Stock {at}", "The tallow is white.") for at in range(40, 46)}
    pages |= {f"Knowledge Base/Notes/Insights/pine-{at}.md": page(at, f"Pine {at}", "Resin runs down the tree.") for at in range(50, 62)}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "the tallow and the wick for Amber"},
                         (collection("Candle deliveries"),))
    assert reached(packet)[0] == ("Amber Quillon", "resolved")
    assert reached(reply) == reached(packet)


@ONE
def test_a_turn_that_names_thirty_pages_counts_what_it_leaves_out(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """A person pastes a list of thirty pages. Python keeps at most 24 of the things that a turn may mean. The engine kept
    all of them, and named another number of pages that are not shown."""
    titles = [f"Tallow works {at}" for at in range(100, 130)]
    pages = {f"Knowledge Base/Products/{title.lower().replace(' ', '-')}.md": page(at, title, "Candles.", "note")
             for at, title in enumerate(titles)}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages,
                         compiled_at(", ".join(titles), 6_000))
    shown = packet["turn_slice"]
    assert len(shown["items"]) + shown["overflow"] == 24
    assert reply["turn_slice"]["overflow"] == shown["overflow"]


#: Each subject is two words that no other page says.
SUBJECTS = ("kelvane throughput", "quillon vantry", "tarnmoor lattice", "brasken ferrule", "ostrel plinth", "wexlow gantry",
            "moorhen spindle", "caldrin trellis", "velmar ratchet", "sorrick mullion", "dunvale capstan", "harrock bevel",
            "pellwick sluice", "thornby gimbal")


@ONE
@pytest.mark.parametrize(("turn", "copies", "named", "more"), [
    # The subjects of one list, of which one has two pages: it is listed, and the others are carried.
    (f"Compare {SUBJECTS[0]}, {SUBJECTS[1]}, {SUBJECTS[2]} and {SUBJECTS[3]}.", {1: 2}, 5, False),
    # More subjects than searches of their own, and more pages than one list shows.
    (" ".join(f"What did we decide about the {one}?" for one in SUBJECTS), dict.fromkeys(range(5), 4), 12, True),
], ids=["list", "many"])
def test_a_turn_that_names_many_subjects_loses_none(  # noqa: F811
        engine, tmp_path, monkeypatch, packets, coordinator_url, turn, copies, named, more):
    """A turn names many subjects. The engine joined their words into few searches, listed the pages of the last ones only,
    and did not say that it left any out."""
    names = [(one, copy) for at, one in enumerate(SUBJECTS) for copy in range(copies.get(at, 1))]
    pages = {f"Knowledge Base/Notes/Insights/paper-{at}.md": page(at, f"Paper {at}", f"The {one} changed in week {copy}.")
             for at, (one, copy) in enumerate(names)}
    pages |= {f"Knowledge Base/Notes/Insights/pine-{at}.md": page(100 + at, f"Pine {at}", "Resin runs down the tree.")
              for at in range(110)}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, compiled_at(turn, 20_000))
    shown = packet["turn_slice"]
    assert len(shown["items"]) + shown.get("overflow", 0) >= named
    assert bool(shown.get("more_named")) is more
    assert reply["turn_slice"] == shown
    assert reply.get("limits") == packet.get("limits")


@ONE
def test_a_page_without_a_date_does_not_come_before_one_with_an_odd_date(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """Two pages each hold a preference; one has no `updated`, the other says `updated: soon`. To Python neither has a
    date, so the later page's comes first. The engine took the missing date for a day of the year nought and put that
    page's preference first."""
    undated = page(1, "Copper lamp", "- [preference] A brass wick suits it ^wick")
    odd = page(2, "Sable shed", "- [preference] A tin roof suits it ^roof").replace("title:", "updated: soon\ntitle:", 1)
    pages = {"Knowledge Base/Notes/Insights/copper-lamp.md": undated, "Knowledge Base/Notes/Insights/sable-shed.md": odd}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, {"turn": "Copper lamp and Sable shed"})
    titles = [item["title"] for item in packet["positions"]["items"]]
    assert titles == ["Sable shed", "Copper lamp"]
    assert [item["title"] for item in reply["positions"]["items"]] == titles


@ONE
def test_the_origins_of_a_lead_stand_in_order(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """The turn's words find a collection and the focus's words claim it. Python lists the origins as turn, focus. The
    engine wrote focus, turn: the same facts, and another generation of the reply."""
    named = ("Copper lamp", "Marrow depot", "Sable shed", "Ivory gate", "Harbour crane", "Kiln yard")
    pages = {f"Knowledge Base/Products/{title.lower().replace(' ', '-')}.md": page(at, title, "Built of oak.", "note")
             for at, title in enumerate(named)}
    args = {"turn": "is the tallow white", "conversation": {"focus": "oil barrel for the " + ", the ".join(named)}}
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, pages, args,
                         (collection("Candle deliveries", "claims:\n  terms:\n  - oil\n  - barrel\n"),))
    origins = [lead["origins"] for lead in packet["task_context"]["candidates"]]
    assert origins == [["turn", "focus"]]
    assert [lead["origins"] for lead in reply["task_context"]["candidates"]] == origins


@ONE
def test_the_keys_of_a_refresh_stand_in_order(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """With `trigger=task_refresh` and little room, Python writes `trigger` and `intent_resolution` before `next_action`.
    The engine wrote them after it, so the reply was not the same byte for byte."""
    packet, reply = told(engine, tmp_path, monkeypatch, packets, coordinator_url, {},
                         {"turn": "late", "max_chars": 500, "trigger": "task_refresh"})
    assert {"trigger", "next_action"} <= set(packet)
    assert list(reply) == list(packet)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("nested", [True, False], ids=["nested", "root"])
def test_random_vaults_and_requests(engine, tmp_path, monkeypatch, packets, coordinator_url, nested):  # noqa: F811
    seconds = float(os.environ.get("EVERMATTER_HUNT_SECONDS", 20))
    start = int(os.environ.get("EVERMATTER_HUNT_SEED", 1))
    log = os.environ.get("EVERMATTER_HUNT_LOG")
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if nested else kbdir.Layout.ROOT)
    tally, until = Tally(), time.monotonic() + seconds
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)

        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", FIRST_NOTE)
                await hunt(client, engine_client, root, packets, Vault(random.Random(start), nested), tally, until,
                           rounds=int(os.environ.get("EVERMATTER_HUNT_ROUNDS", 6)), turns=int(os.environ.get("EVERMATTER_HUNT_TURNS", 40)))

        readiness.reset()
        try:
            asyncio.run(scenario())
        finally:
            readiness.reset()
            if log:
                with open(log, "a", encoding="utf-8") as out:
                    out.write(json.dumps({"seed": start, "nested": nested, "vaults": tally.vaults, "asked": tally.asked,
                                          "served": tally.served, "refused": tally.refused, "changed": tally.changed,
                                          "refused_writes": tally.refused_writes, "slowest": tally.slowest,
                                          "found": tally.found}, ensure_ascii=False) + "\n")
    assert tally.served and not tally.found, tally.found[0]["args"] if tally.found else tally.refused
