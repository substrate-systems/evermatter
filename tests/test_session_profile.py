"""The whole profile of a session's product, served on a path of its own.

A session's product profile used to reach the agent only as part of the recall packet: late with it, and cut at a
size that counts references. Each case runs the real command over a seeded vault. What only a real vault catches: a
failure told as "no profile", a cut that is not counted, a hidden page that changes a field, and an existing reply
that moves by one byte.
"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
import test_domain_profiles
from starlette.testclient import TestClient
from test_context_catalogue import _page, _write
from test_domain_profiles import (
    KB,
    PROFILES,
    RULE,
    _activate,
    _profile,
    _refresh,
    _set_budgets,
)
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import (
    commands,
    context_catalogue,
    domain_profiles,
    server,
    session_units,
    unit_corrections,
    working_set_currency,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import egress, principal
from evermatter.writer_lease import invoke_command

# The profile suite's vault, re-exported by assignment: a test that takes it is then no redefinition.
profiles_vault = test_domain_profiles.profiles_vault

REGISTRY = f"{KB}/_Schema/project-keys.yaml"
ATLAS, HARBOR, BEACON = "github.com/acme/atlas", "github.com/acme/harbor", "github.com/acme/beacon"
PROJECTS = (
    "projects:\n"
    f"  atlas:\n    path: Projects/Atlas\n    domain: cooking\n    repositories:\n      - {ATLAS}\n"
    f"  harbor:\n    path: Projects/Harbor\n    domain: games\n    repositories:\n      - {HARBOR}\n"
    f"  beacon:\n    path: Projects/Beacon\n    domain: travel\n    repositories:\n      - {BEACON}\n"
)
GOALS = [f"Goal {number:02d} keeps every braise slow and warm." for number in range(1, 25)]


@pytest.fixture(autouse=True)
def _roomy_replacement_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # What the path serves is under test here, not how fast: see `test_domain_profiles`.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    monkeypatch.setattr(domain_profiles, "SESSION_REPLACEMENT_SECONDS", 30.0)


def _lines(texts: list[str], prefix: str = "g") -> str:
    return "".join(f"- [goal] {text} ^{prefix}{at}\n" for at, text in enumerate(texts))


@pytest.fixture
def bound(profiles_vault):
    """Three bound products: Atlas (cooking, 24 goals), Harbor (games, whose parent is media) and Beacon (no page)."""
    taxonomy = test_domain_profiles.TAXONOMY + "  travel: {label: Travel}\n"
    _write(profiles_vault, f"{KB}/_Schema/source-taxonomy.yaml", taxonomy)
    _write(profiles_vault, REGISTRY, PROJECTS)
    _profile(profiles_vault, "cooking", ["cooking"], _lines(GOALS))
    _refresh(profiles_vault)
    return profiles_vault


def _ask(root: Path, *repositories: str, who=None, **arguments) -> dict:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "session_profile")
    with principal.request_scope(who or principal.owner_principal(surface="library")):
        return invoke_command(command, root, repositories=list(repositories), **arguments)


def _entry(reply: dict, domain: str) -> dict:
    (found,) = (entry for entry in reply["profiles"] if entry["domain"] == domain)
    return found


def _texts(entry: dict) -> list[str]:
    return [line["text"] for line in entry["lines"]]


def _context_pages(root: Path) -> list[str]:
    catalogue = context_catalogue.ContextCatalogue(root)
    try:
        return [entry.path for entry in catalogue.entries_by_id(catalogue.profile_ids())]
    finally:
        catalogue.close()


def _stored_pages(root: Path) -> set[str]:
    """Every page that the catalogue has a row for, also one of a closed folder, which no read of it gives."""
    with closing(sqlite3.connect(context_catalogue.sidecar_path(root))) as conn:
        return {path for path, in conn.execute("SELECT path FROM entries WHERE profile = 1")}


def _printed(entry: dict) -> int:
    return sum(
        len(domain_profiles.item_line(entry["label"], {key: line[key] for key in line if key != "ref"}))
        for line in entry["lines"]
    )


NAMED_ONLY = {"lines": [], "live": None, "omitted": None, "unreadable": None}


def _is_named_only(entry: dict) -> bool:
    return bool(entry["pages"]) and all(entry[key] == value for key, value in NAMED_ONLY.items())


# --- the path --------------------------------------------------------------------------------------------


def test_a_start_reads_the_profile_on_the_owners_day(bound, monkeypatch) -> None:
    """Admission took the owner's day and the selection the server's, so a line could be over on one and not the other."""
    last = (date.today() + timedelta(days=1)).isoformat()
    _profile(bound, "cooking", ["cooking"], f"## Constraint\n- id: feast\n- as_of: 2026-01-01\n- until: {last}\n\nThe feast is planned.\n")
    _refresh(bound)
    assert any("feast" in text for text in _texts(_ask(bound, ATLAS)["profiles"][0]))

    monkeypatch.setattr(working_set_currency, "owner_day", lambda root: date.today() + timedelta(days=3))

    assert not any("feast" in text for entry in _ask(bound, ATLAS)["profiles"] for text in _texts(entry))


def test_a_bound_product_with_24_lines_is_whole_in_page_order(bound) -> None:
    reply = _ask(bound, ATLAS)

    assert reply["state"] == "ready"
    (entry,) = reply["profiles"]
    assert _texts(entry) == GOALS
    assert (entry["domain"], entry["label"], entry["role"]) == ("cooking", "Cooking", "product")
    assert (entry["live"], entry["omitted"], entry["unreadable"]) == (24, 0, 0)
    assert len(entry["pages"]) == 1 and all(line["ref"].startswith("evermatter://") for line in entry["lines"])
    assert "standing goals" in reply["about"]
    # One meaning for 24 lines of one category, with no reference to a line.
    (goal,) = reply["category_definitions"]
    assert goal["category"] == "goal" and "refs" not in goal


def test_a_second_product_and_a_parent_follow_whole_inside_the_ceiling(bound) -> None:
    reply = _ask(bound, ATLAS, HARBOR)

    assert [(entry["domain"], entry["role"]) for entry in reply["profiles"]] == [
        ("cooking", "product"), ("games", "product"), ("media", "parent"),
    ]
    assert _texts(_entry(reply, "games")) == [RULE["games"]] and _texts(_entry(reply, "media")) == [RULE["media"]]


def test_the_profile_of_another_client_stays_out_of_a_start(bound) -> None:
    """A parent domain that the registry gives to one client came at the start of another project's session."""
    _write(bound, REGISTRY, PROJECTS + "  quay:\n    path: Projects/Quay\n    domain: media\n    tenant_scoped: true\n")
    _refresh(bound)

    assert [entry["domain"] for entry in _ask(bound, HARBOR)["profiles"]] == ["games"]


def test_profiles_that_do_not_fit_whole_all_come_with_their_long_lines_cut(bound) -> None:
    cooking = [f"{at} " + "slow " * 95 for at in range(12)]
    _profile(bound, "cooking", ["cooking"], _lines(cooking))
    _profile(bound, "games", ["games"], _lines([f"{at} " + "table " * 90 for at in range(6)]))
    _refresh(bound)

    reply = _ask(bound, ATLAS, HARBOR)

    # The first product needs no cut: the later ones fit at a shorter length.
    assert _texts(_entry(reply, "cooking")) == [text.strip() for text in cooking]
    games = _entry(reply, "games")
    assert (games["live"], games["omitted"], games["shortened"]) == (6, 0, 6)
    assert all(text.endswith("table …") for text in _texts(games))
    assert _texts(_entry(reply, "media")) == [RULE["media"]]
    assert sum(_printed(entry) for entry in reply["profiles"]) <= domain_profiles.SESSION_PROFILE_MAX_CHARS


def test_a_parent_that_does_not_fit_at_its_shortest_is_named_with_its_page(bound) -> None:
    _profile(bound, "media", ["media"], _lines([f"{at} " + "finished " * 60 for at in range(60)]))
    _refresh(bound)

    reply = _ask(bound, HARBOR)

    assert _texts(_entry(reply, "games")) == [RULE["games"]]
    assert _is_named_only(_entry(reply, "media")) and _entry(reply, "media")["role"] == "parent"


@pytest.mark.parametrize("repositories", [(BEACON,), ("github.com/acme/unlisted",), ()])
def test_a_folder_without_a_profile_is_none_and_the_reply_gives_no_reason(bound, repositories) -> None:
    assert _ask(bound, *repositories) == {
        "state": "none", "profiles": [], "about": "No profile was found for this folder's work.",
    }


def test_the_folder_and_its_repository_find_the_product_as_recall_does(bound) -> None:
    assert _ask(bound, repository=f"git@{ATLAS.replace('/', ':', 1)}.git") == _ask(bound, ATLAS)
    assert _entry(_ask(bound, workspace="Atlas"), "cooking")["live"] == 24


@pytest.fixture
def client(bound, monkeypatch):
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(bound))
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "sekret")
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    return TestClient(server.build_server(require_auth=False).http_app())


def test_the_route_asks_for_credentials_and_takes_nothing_about_a_turn(client) -> None:
    body, key = {"repositories": [ATLAS]}, {"Authorization": "Bearer sekret"}

    served = client.post("/api/session_profile", json=body, headers=key)
    refused = [
        client.post("/api/session_profile", json=body, headers=headers).status_code
        for headers in ({}, {"Authorization": "Bearer wrong"})
    ]
    with_turn = client.post("/api/session_profile", json={**body, "turn": "slow braises"}, headers=key)
    fifth = client.post("/api/session_profile", json={"repositories": [f"github.com/acme/r{n}" for n in range(5)]}, headers=key)

    assert served.status_code == 200 and served.json()["data"]["profiles"][0]["live"] == 24
    assert refused == [401, 401]
    assert with_turn.status_code == 400
    assert fifth.status_code == 400 and fifth.json()["error"]["code"] == "INVALID_REPOSITORIES"


# --- the states ------------------------------------------------------------------------------------------

UNAVAILABLE = {"state": "unavailable", "profiles": [], "about": "The profile for this folder's work could not be read."}


@pytest.mark.parametrize("answer", [(context_catalogue.UNAVAILABLE, None, False), (context_catalogue.WARMING, None, False)])
def test_an_unreadable_catalogue_is_unavailable(bound, monkeypatch, answer) -> None:
    monkeypatch.setattr(context_catalogue, "ensure_unlisted", lambda *a, **k: answer)

    assert _ask(bound, ATLAS) == UNAVAILABLE


def test_a_catalogue_that_fails_while_it_is_read_is_unavailable(bound, monkeypatch) -> None:
    def broken(self):
        raise OSError("disk")

    monkeypatch.setattr(context_catalogue.ContextCatalogue, "profile_ids", broken)

    assert _ask(bound, ATLAS) == UNAVAILABLE


@pytest.mark.parametrize("registry", ["projects: [\n", "projects: none\n", "projects:\n" + "  # padding\n" * 200_000])
def test_a_project_registry_that_cannot_be_read_is_unavailable_and_not_none(bound, registry) -> None:
    (bound / REGISTRY).write_text(registry, encoding="utf-8")

    assert _ask(bound, ATLAS) == UNAVAILABLE


def test_a_vault_without_a_project_registry_has_no_product(bound) -> None:
    (bound / REGISTRY).unlink()

    assert _ask(bound, ATLAS)["state"] == "none"


def test_a_start_during_a_save_shows_the_lines_and_says_that_they_were_not_checked(bound, monkeypatch) -> None:
    checked = _ask(bound, ATLAS)
    # What the lookup answers while a save has moved the graph, or when its time is up.
    monkeypatch.setattr(unit_corrections, "discover", lambda *_args, **_kwargs: {"status": "unavailable", "replaced": None})

    reply = _ask(bound, ATLAS)

    assert reply["state"] == "ready"
    assert _texts(_entry(reply, "cooking")) == _texts(_entry(checked, "cooking"))
    assert reply["about"] == checked["about"] + domain_profiles.SESSION_UNPROVEN


def test_an_unreadable_domain_registry_is_unavailable(bound) -> None:
    (bound / f"{KB}/_Schema/source-taxonomy.yaml").write_text("domains: [\n", encoding="utf-8")

    assert _ask(bound, ATLAS) == UNAVAILABLE


def _pending(monkeypatch, *paths: str) -> None:
    monkeypatch.setattr(context_catalogue.ContextCatalogue, "pending", lambda self: dict.fromkeys(paths, "deferred"))


def test_a_pending_page_counts_by_whose_profile_it_is(bound, monkeypatch) -> None:
    whole = _ask(bound, HARBOR, ATLAS)

    _pending(monkeypatch, f"{PROFILES}/games.md")
    assert _ask(bound, HARBOR, ATLAS) == UNAVAILABLE, "the first product's own page"
    second = _ask(bound, ATLAS, HARBOR)
    _pending(monkeypatch, f"{PROFILES}/media.md")
    parent = _ask(bound, HARBOR, ATLAS)
    _pending(monkeypatch, f"{PROFILES}/music.md")
    other = _ask(bound, HARBOR, ATLAS)

    assert _is_named_only(_entry(second, "games")) and _entry(second, "cooking")["live"] == 24
    assert _is_named_only(_entry(parent, "media")) and _texts(_entry(parent, "games")) == [RULE["games"]]
    assert other == whole


def test_a_new_page_of_unknown_topics_counts_only_when_no_profile_was_found(bound, monkeypatch) -> None:
    whole = _ask(bound, ATLAS)
    _pending(monkeypatch, f"{PROFILES}/not-folded-yet.md")

    assert _ask(bound, ATLAS) == whole
    assert _ask(bound, BEACON) == UNAVAILABLE


def test_a_catalogue_behind_by_pages_nothing_can_name_never_reads_as_none(bound, monkeypatch) -> None:
    real = context_catalogue.ensure_unlisted
    monkeypatch.setattr(context_catalogue, "ensure_unlisted", lambda *a, **k: (*real(*a, **k)[:2], True))
    monkeypatch.setattr(context_catalogue, "unfolded", lambda root, catalogue: None)

    assert _ask(bound, BEACON) == UNAVAILABLE
    assert _entry(_ask(bound, ATLAS), "cooking")["live"] == 24


def test_a_page_that_fails_to_open_counts_as_a_pending_one(bound, monkeypatch) -> None:
    real = session_units.vault.read_guarded_text

    def read(root, path, *args, **kwargs):
        if Path(path).name == "games.md":
            raise OSError("locked")
        return real(root, path, *args, **kwargs)

    monkeypatch.setattr(session_units.vault, "read_guarded_text", read)

    assert _ask(bound, HARBOR) == UNAVAILABLE
    reply = _ask(bound, ATLAS, HARBOR)
    assert _entry(reply, "cooking")["live"] == 24 and _is_named_only(_entry(reply, "games"))


@pytest.mark.parametrize("lost", ["line", "page", "source access"])
def test_a_release_lost_after_the_compile_withholds_the_whole_reply(bound, monkeypatch, lost) -> None:
    real = domain_profiles.compile_session_profile

    def compile_then_lose(root, caller, **arguments):
        compiled = real(root, caller, **arguments)
        assert compiled.reply["state"] == "ready"
        if lost == "source access":
            monkeypatch.setattr(egress, "unrestricted_source_access", lambda *a, **k: False)
        else:
            hidden = _page(root, "hidden") if lost == "line" else f"{PROFILES}/cooking.md"
            _withhold(root, hidden, ceiling=0)
        return compiled

    if lost == "line":
        link = _page(bound, "hidden").removesuffix(".md")
        _profile(bound, "cooking", ["cooking"], _lines([*GOALS, f"Follow [[{link}]]."]))
        _refresh(bound)
    monkeypatch.setattr(domain_profiles, "compile_session_profile", compile_then_lose)
    who = None if lost == "source access" else _external()

    assert _ask(bound, ATLAS, who=who) == UNAVAILABLE


@pytest.mark.parametrize("budget", ["domain_profile_max_chars", "profiles_max_chars", "profile_subject_domains_max"])
def test_a_budget_of_zero_is_off(bound, budget) -> None:
    _set_budgets(bound, **{budget: 0})

    assert _ask(bound, ATLAS) == {"state": "off", "profiles": [], "about": "Profiles are switched off."}


def test_the_switch_is_off(bound, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PROFILES", "off")

    assert _ask(bound, ATLAS)["state"] == "off"


@pytest.mark.parametrize("hidden", ["cooking", "games", "media"])
def test_a_hidden_page_gives_the_reply_of_a_vault_without_it(bound, monkeypatch, hidden) -> None:
    path = f"{PROFILES}/{hidden}.md"
    _withhold(bound, path, ceiling=0)
    _refresh(bound)
    _pending(monkeypatch, path)  # a hidden page is no reason for `unavailable` either
    withheld = _ask(bound, ATLAS, HARBOR, who=_external())
    monkeypatch.undo()
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)

    (bound / path).unlink()
    _refresh(bound)

    assert withheld == _ask(bound, ATLAS, HARBOR, who=_external())
    assert hidden not in json.dumps(withheld["profiles"])


@pytest.mark.parametrize("refreshed", [False, True])
def test_a_page_in_an_excluded_folder_is_no_profile_for_its_owner(bound, refreshed) -> None:
    """The rule holds at once: the index may still hold the page when the owner closes its folder."""
    assert _texts(_entry(_ask(bound, ATLAS), "cooking")) == GOALS
    _write(bound, f"{KB}/_access.yaml", f"excluded:\n  - {PROFILES.removeprefix(KB + '/')}\n")
    if refreshed:
        _refresh(bound)

    reply = _ask(bound, ATLAS)

    assert (reply["state"], reply.get("profiles", [])) == ("none", [])


CLOSED = "Notes/Closed"


def _close(root: Path) -> None:
    _write(root, f"{KB}/_access.yaml", f"excluded:\n  - {CLOSED}\n")


@pytest.mark.parametrize("who", [None, _external()], ids=["owner", "external"])
@pytest.mark.parametrize("state", ["indexed", "pending"])
def test_a_closed_page_beside_an_open_one_is_not_named(bound, monkeypatch, who, state) -> None:
    """A profile that is named only lists its pages unread, so no read of a page can leave the closed one out."""
    _profile(bound, "cooking", ["cooking"], _lines([f"{at} " + "slow " * 95 for at in range(12)]))
    _profile(bound, "games", ["games"], _lines([f"{at} " + "table " * 90 for at in range(60)]))
    _close(bound)
    _refresh(bound)
    absent = _ask(bound, ATLAS, HARBOR, who=who)
    assert _is_named_only(_entry(absent, "games"))

    path = f"{KB}/{CLOSED}/secret-games.md"
    _write(bound, path, "---\ntype: profile\nstatus: active\ntopics: [games]\n---\n\n- [goal] Keep the closed table shut. ^c1\n")
    _refresh(bound)
    assert path in _stored_pages(bound), "the catalogue holds the page, so only the rule leaves it out"
    if state == "pending":
        _pending(monkeypatch, path)

    assert _ask(bound, ATLAS, HARBOR, who=who) == absent


@pytest.mark.parametrize("who", [None, _external()], ids=["owner", "external"])
def test_a_closed_page_that_is_not_read_yet_leaves_none_as_it_is(bound, monkeypatch, who) -> None:
    path = f"{KB}/{CLOSED}/unread.md"
    absent = _ask(bound, BEACON, who=who)
    assert absent["state"] == "none"
    _pending(monkeypatch, path)
    monkeypatch.setattr(context_catalogue.ContextCatalogue, "paths_without_entry", lambda self, behind: list(behind))
    assert _ask(bound, BEACON, who=who) == UNAVAILABLE, "an open page that nobody read may be the profile"
    _close(bound)

    assert _ask(bound, BEACON, who=who) == absent


def test_a_folder_closed_after_the_compile_withholds_the_reply(bound, monkeypatch) -> None:
    compiled = domain_profiles.compile_session_profile

    def compile_then_close(*args, **kwargs):
        found = compiled(*args, **kwargs)
        _write(bound, f"{KB}/_access.yaml", f"excluded:\n  - {PROFILES.removeprefix(KB + '/')}\n")
        return found

    monkeypatch.setattr(domain_profiles, "compile_session_profile", compile_then_close)

    assert _ask(bound, ATLAS) == UNAVAILABLE


def test_a_hidden_line_gives_the_reply_of_a_vault_without_it(bound) -> None:
    hidden = _page(bound, "hidden")
    _withhold(bound, hidden, ceiling=0)
    link = f"- [goal] Follow [[{hidden.removesuffix('.md')}]]. ^link\n"
    replies = []
    for extra in ("", link):
        _profile(bound, "cooking", ["cooking"], _lines(GOALS) + extra)
        _refresh(bound)
        replies.append(_ask(bound, ATLAS, who=_external()))
    _profile(bound, "cooking", ["cooking"], link)
    _refresh(bound)

    assert replies[0] == replies[1] and replies[0]["profiles"][0]["live"] == 24
    assert _ask(bound, ATLAS, who=_external())["state"] == "none"


def test_a_line_keeps_the_exception_and_the_tags_at_its_end(bound) -> None:
    texts = [
        "Never ship on a Friday (except a security fix)", "Use the blue pan only for #fish",
        "Keep the menu short #weekday #dinner (guests (four or more) excepted)",
    ]
    _profile(bound, "cooking", ["cooking"], _lines(texts))
    _refresh(bound)

    assert _texts(_entry(_ask(bound, ATLAS), "cooking")) == texts


def test_a_withheld_page_named_in_a_lines_context_withholds_the_line(bound) -> None:
    hidden = _page(bound, "hidden")
    _withhold(bound, hidden, ceiling=0)
    _profile(
        bound, "cooking", ["cooking"], f"- [goal] First. ^a\n- [goal] Second (see [[{hidden.removesuffix('.md')}]]) ^b\n",
    )
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS, who=_external()), "cooking")

    assert (_texts(entry), entry["live"], entry["omitted"]) == (["First."], 1, 0)


# --- the counts -----------------------------------------------------------------------------------------


def test_the_newest_line_of_a_long_profile_comes_and_only_the_longest_are_cut(bound) -> None:
    long = "Braise it slowly. " + "Keep the lid on the pot. " * 200
    texts = ["Short first goal.", long, "Salt first. " + long, "Short last goal."]
    _profile(bound, "cooking", ["cooking"], _lines(texts))
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS), "cooking")

    first, second, third, last = _texts(entry)
    assert (first, last) == (texts[0], texts[3])
    assert all(text.endswith("Keep the lid on the pot. …") for text in (second, third))
    assert (entry["live"], entry["omitted"], entry["shortened"]) == (4, 0, 2)
    assert [bool(line.get("shortened")) for line in entry["lines"]] == [False, True, True, False]


def test_a_line_that_is_cut_short_keeps_the_exception_at_its_end(bound) -> None:
    rule = "Never ship on a Friday. " + "The week needs a quiet end. " * 200
    _profile(bound, "cooking", ["cooking"], _lines([rule + "(except a security fix)", rule + "#weekday"]))
    _refresh(bound)

    first, second = _texts(_entry(_ask(bound, ATLAS), "cooking"))

    assert first.startswith("Never ship on a Friday.") and first.endswith("quiet end. … (except a security fix)")
    assert second.startswith("Never ship on a Friday.") and second.endswith("quiet end. … #weekday")


def test_a_profile_of_too_many_lines_loses_its_end_and_counts_it(bound) -> None:
    _profile(bound, "cooking", ["cooking"], _lines([f"{at} " + "slow " * 60 for at in range(70)]))
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS), "cooking")

    assert entry["live"] == 70 and 0 < entry["omitted"] < 70
    assert entry["lines"][0]["text"].startswith("0 slow") and len(entry["lines"]) == 70 - entry["omitted"]


def test_the_ceiling_counts_printed_lines_without_their_references(bound) -> None:
    def one_line(length: int) -> dict:
        _profile(bound, "cooking", ["cooking"], _lines(["d" * length]))
        _refresh(bound)
        return _entry(_ask(bound, ATLAS), "cooking")

    about = len(_ask(bound, ATLAS)["about"])
    ceiling = min(
        domain_profiles.SESSION_PROFILE_MAX_CHARS,
        domain_profiles.SESSION_TEXT_MAX_CHARS - domain_profiles.SESSION_TEXT_REST_CHARS - about,
    )
    fits = ceiling - len("- profile Cooking: [goal] ")

    at_the_ceiling = one_line(fits)
    assert at_the_ceiling["shortened"] == 0 and _printed(at_the_ceiling) == ceiling
    over = one_line(fits + 1)
    assert (over["live"], over["omitted"], over["shortened"]) == (1, 0, 1) and _printed(over) <= ceiling


BROKEN = "- [goal: warm] A bracket that no category can have.\n"


def test_a_broken_line_is_counted_and_an_ordinary_bullet_is_not(bound) -> None:
    _profile(
        bound, "cooking", ["cooking"],
        "- [goal] First. ^a\n- An ordinary bullet.\n" + BROKEN + "- [goal] Twin one. ^twin\n- [goal] Twin two, ^twin\n  in two rows.\n",
    )
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS), "cooking")

    assert _texts(entry) == ["First."]
    # The twins share an anchor, so neither has an address to be served under.
    assert (entry["live"], entry["omitted"], entry["unreadable"]) == (1, 0, 3)


def test_a_line_that_goes_on_in_a_second_row_is_counted(bound) -> None:
    _profile(
        bound, "cooking", ["cooking"],
        "- [goal] Never ship on a Friday,\n  except a security fix. ^a\n- [goal] Second. ^b\n\nA paragraph.\n"
        "- [goal] Third. ^c\n## A heading\n",
    )
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS), "cooking")

    assert (entry["live"], entry["omitted"], entry["unreadable"]) == (3, 0, 1)


def test_text_indented_below_a_line_is_counted_and_a_line_below_a_line_is_not(bound) -> None:
    _profile(
        bound, "cooking", ["cooking"],
        "- [goal] Never ship on a Friday, except: ^a\n  - a security fix\n  - a lost release\n"
        "- [goal] Never ship at night. ^b\n\n  This does not hold for a security fix.\n"
        "- [goal] Outer. ^c\n  - [goal] Inner. ^d\n    - of the inner line\n"
        "- [goal] Whole. ^e\n  - [goal] Also whole. ^f\n\nA paragraph.\n",
    )
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS), "cooking")

    assert (entry["live"], entry["unreadable"]) == (6, 3)  # the first two and the inner line


@pytest.mark.parametrize(("body", "state"), [("My goals, in prose.\n", "ready"), ("- A plain bullet.\n", "ready"), ("## Goals\n<!-- Your goals here. -->\n", "none")])
def test_a_page_with_text_and_no_line_is_told_and_not_none(bound, body, state) -> None:
    _profile(bound, "cooking", ["cooking"], body)
    _refresh(bound)

    reply = _ask(bound, ATLAS)

    assert reply["state"] == state
    assert [(entry["live"], entry["unreadable"]) for entry in reply["profiles"]] == [(0, 1)] * (state == "ready")


def test_a_line_separator_from_pasted_text_costs_no_profile_and_hides_no_exception(bound) -> None:
    _profile(
        bound, "cooking", ["cooking"],
        "Pasted\u2028text\u2028here.\n\n- [goal] Never ship on a Friday\u2028except a security fix. ^a\n- [goal] Second. ^b\n",
    )
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS), "cooking")

    assert (entry["live"], entry["unreadable"]) == (2, 1)


def test_a_page_whose_only_line_is_broken_is_told_and_not_none(bound) -> None:
    _profile(bound, "cooking", ["cooking"], BROKEN)
    _refresh(bound)

    reply = _ask(bound, ATLAS)

    assert reply["state"] == "ready"
    assert (_entry(reply, "cooking")["live"], _entry(reply, "cooking")["unreadable"]) == (0, 1)


def test_a_restricted_caller_gets_no_count_of_unreadable_lines(bound) -> None:
    _withhold(bound, _page(bound, "hidden"), ceiling=0)
    _profile(bound, "cooking", ["cooking"], "- [goal] First. ^a\n" + BROKEN)
    _refresh(bound)

    entry = _entry(_ask(bound, ATLAS, who=_external()), "cooking")

    assert (entry["live"], entry["omitted"], entry["unreadable"]) == (1, 0, None)


def test_archived_superseded_and_expired_lines_stay_out_and_a_due_review_is_shown(bound) -> None:
    _profile(
        bound, "cooking", ["cooking"],
        "- [goal] Kept. ^kept\n\n## Claim\n- id: over\n- until: 2020-01-01\n\nOver.\n\n"
        "## Claim\n- id: look\n- check_by: 2020-01-01\n\nLook again.\n",
    )
    _write(
        bound, f"{PROFILES}/cooking-old.md",
        "---\ntype: profile\nstatus: archived\ntopics: [cooking]\n---\n\n# Old\n\n- [goal] Archived. ^old\n" + BROKEN,
    )
    _write(
        bound, f"{PROFILES}/cooking-replaced.md",
        "---\ntype: profile\nstatus: active\ntopics: [cooking]\nsuperseded_by: '[[cooking]]'\n---\n\n# R\n\n- [goal] Gone. ^r\n",
    )
    _refresh(bound)
    today = _activate(bound, "", repositories=[ATLAS])["domain_profiles"]["profiles"]

    entry = _entry(_ask(bound, ATLAS), "cooking")

    assert entry["lines"] == _entry({"profiles": today}, "cooking")["lines"], "as the recall reply has them"
    assert _texts(entry) == ["Kept.", "Look again."] and entry["lines"][1]["review_due"] == "2020-01-01"
    assert (entry["live"], entry["unreadable"]) == (2, 0) and len(entry["pages"]) == 1


def test_a_category_that_two_pages_define_differently_is_left_undefined() -> None:
    one, two = {"category": "goal", "definition": "An aim."}, {"category": "goal", "definition": "A score."}
    rule = {"category": "rule", "definition": "A limit."}

    assert domain_profiles._define_once([one, rule, two, rule], 500) == [rule]  # noqa: SLF001
    assert domain_profiles._define_once([one, rule], 45) == [one]  # noqa: SLF001 - one that does not fit is left out


# --- nothing else changes -------------------------------------------------------------------------------


def _stable(value: object) -> object:
    """A reply without what two calls of one build never share: the identity that each one mints."""
    if isinstance(value, dict):
        return {key: _stable(item) for key, item in value.items() if key not in {"continuity", "served_context_id"}}
    return [_stable(item) for item in value] if isinstance(value, list) else value


@pytest.mark.parametrize("each", [1200, 8000])
def test_a_recall_reply_is_the_same_after_a_call_of_the_new_path(bound, monkeypatch, each) -> None:
    """A shared cache entry or size rule would give recall the longer profile once a session start had read it."""
    _set_budgets(bound, domain_profile_max_chars=each, profiles_max_chars=8000)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(bound))
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "sekret")
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    mcp = server.build_server(require_auth=False)
    client, key = TestClient(mcp.http_app()), {"Authorization": "Bearer sekret"}
    arguments = {"turn": "", "repositories": [ATLAS, HARBOR]}

    def replies() -> list[str]:
        rest = client.post("/api/recall_context", json=arguments, headers=key).json()["data"]
        connector = asyncio.run(mcp.call_tool("recall_context", arguments, run_middleware=False)).structured_content
        assert rest["domain_profiles"]["profiles"][0]["domain"] == "cooking"
        return [json.dumps(_stable(reply)) for reply in (rest, connector)]

    before = replies()
    asked = client.post("/api/session_profile", json={"repositories": [ATLAS, HARBOR]}, headers=key)

    assert asked.json()["data"]["state"] == "ready"
    assert replies() == before


def test_the_hook_prints_what_the_route_serves(client, monkeypatch, tmp_path, capsys) -> None:
    """The hook's own suite answers with replies written there; this one fails when the request or the reply moves."""
    for name, value in (
        ("HOOK_HOME", str(tmp_path / "hook-home")), ("HOOK_CLIENT", "claude"), ("PROMINENCE", "balanced"),
        ("RETRIEVE_INJECT", "mcp"), ("SERVICE_ENV", str(tmp_path / "absent.env")),
    ):
        monkeypatch.setenv(f"EVERMATTER_{name}", value)
    monkeypatch.setattr(hook, "attribution", lambda *_: {"client": "claude", "session": "s", "repositories": [ATLAS]})
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps({"session_id": "s", "cwd": str(tmp_path)})))

    class Lane:
        origin = "http://service"

        def post(self, url, body, timeout, headers=None):
            reply = client.post(url.removeprefix(self.origin), content=body, headers={"Authorization": "Bearer sekret"})
            return reply.status_code, reply.content

    monkeypatch.setattr(hook, "_credentialed_lanes", lambda: iter([Lane()]))

    assert hook.main(["--session-profile"]) == 0

    lines = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"].splitlines()
    assert lines[1:25] == [f"- profile Cooking: [goal] {goal}" for goal in GOALS]
    assert lines[25].endswith("its page is [Knowledge Base/Notes/Profiles/cooking.md]") and len(lines) == 27
    assert "outcome=complete shown=24 live=24" in (tmp_path / "hook-home" / "evermatter-retrieve-nudge.log").read_text()


def test_the_path_is_no_tool(bound) -> None:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "session_profile")

    assert command.surfaces == frozenset({"rest"})
    assert command.agent_listed is False
