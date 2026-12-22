"""A save of a standing choice names the earlier ones still in force on its subject, for the caller's own view."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from granted_writer import grant_writer
from test_context_catalogue import KB, _built, _page, _write
from test_governance_egress import _external, _receipt_records
from test_latency_gate import _seed_freshness_live
from test_working_set_withheld_twins import _withhold
from test_write_intake import _command, _Hold, _send, _wait_for_state
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name

from evermatter import (
    commands,
    context_catalogue,
    lexstore,
    public_surface,
    request_budget,
    semantic_contract,
    supersession_candidates,
    write_intake,
    write_intake_access,
)
from evermatter.commands import op_remember
from evermatter.governance import egress, principal
from evermatter.writer_lease import invoke_command

#: What a save really waits for the check, which the timing test sets back.
SHIPPED_SECONDS = supersession_candidates.MAX_SECONDS

SUBJECT_PAGE = "kiln-schedule"
EARLIER = "The kiln fires glaze loads on weekdays only"
OTHER = "Bisque loads candle overnight"


@pytest.fixture(autouse=True)
def _unhurried(monkeypatch: Any) -> None:
    """A first read on a cold vault can outlast the shipped limit, which these tests are not about."""
    monkeypatch.setattr(supersession_candidates, "MAX_SECONDS", 30.0)


def _taxonomy(vault: Path) -> None:
    _write(vault, f"{KB}/_Schema/source-taxonomy.yaml", "schema_version: 1\ndomains:\n  kilns: {label: Kilns, path_label: Kilns}\n  garden: {label: Garden, path_label: Garden}\n")


def _ready(vault: Path) -> None:
    """The vault as a running service holds it: file events live, and every index and the catalogue folded."""
    _seed_freshness_live(vault)
    _built(vault).close()
    context_catalogue._fold_all(vault, "", "test")
    lexstore.ensure_fresh(vault)


def _token() -> str:
    """A GitHub-token-shaped string, built from parts so no scanner reads it as a real credential."""
    return "ghp_" + "".join(["a1B2c3", "D4e5F6", "g7H8i9", "J0k1L2", "m3N4o5", "P6q7R8"])


def _call(vault: Path, tool: str, arguments: dict[str, Any], caller: Any = None) -> dict[str, Any]:
    """One typed tool call as an agent makes it, translated and run through the command dispatcher as `caller`."""
    surface = public_surface.public_surface()
    command, leaf = surface.resolve(tool, arguments, commands.PRODUCT_COMMANDS, strict=False, passthrough=frozenset())
    with principal.request_scope(caller or principal.owner_principal(surface="mcp")):
        return invoke_command(command, vault, **leaf)


def _decision_note(title: str, line: str, **extra: Any) -> dict[str, Any]:
    return {
        "title": title, "type": "insight", "content": f"## Observations\n\n- [decision] {line}\n",
        "unlinked_reason": "No other page concerns this kiln choice.", **extra,
    }


def _kiln_vault(vault: Path) -> str:
    _taxonomy(vault)
    page = _page(vault, SUBJECT_PAGE, "topics: [kilns]\n", f"- [decision] {EARLIER} ^weekdays\n\n- [fact] The kiln has two shelves ^shelves\n")
    _ready(vault)
    return page


def test_a_newer_decision_on_the_subject_lists_the_older_one_and_a_preview_writes_nothing(
    vault: Path,
) -> None:
    """Two decisions on one subject stayed in force together because the agent never searched before it saved."""
    _kiln_vault(vault)
    before = sorted(path.name for path in vault.rglob("*.md"))
    note = _decision_note("Kiln weekend firing", "The kiln fires glaze loads on any day with a sitter present.", domain="kilns")

    preview = _call(vault, "create_note", {**note, "preview": True})

    assert [item["ref"].partition("#")[2] for item in preview["possible_supersedes"]] == ["weekdays"]
    assert preview["possible_supersedes"][0]["line"] == EARLIER
    assert sorted(path.name for path in vault.rglob("*.md")) == before

    saved = _call(vault, "create_note", note)

    assert [item["line"] for item in saved["possible_supersedes"]] == [EARLIER]
    # The earlier rule is still in force: the list names it, it retires nothing.
    assert f"- [decision] {EARLIER}" in (vault / KB / "Notes/Insights/kiln-schedule.md").read_text(encoding="utf-8")


def test_an_observation_on_a_page_of_the_subject_lists_the_rules_in_force_on_that_page(
    vault: Path,
) -> None:
    page = _kiln_vault(vault)

    reply = _call(vault, "add_observation", {
        "note": page, "category": "decision", "text": "Weekends are allowed with a sitter present.", "preview": True,
    })

    assert [item["line"] for item in reply["possible_supersedes"]] == [EARLIER]


def test_a_save_that_is_not_a_standing_choice_or_has_no_subject_lists_nothing(
    vault: Path,
) -> None:
    """A fact is not a rule; a decision with no domain, project or topic shares no subject with anything."""
    _kiln_vault(vault)

    fact = _call(vault, "create_note", {
        "title": "Kiln shelf count", "type": "insight", "content": "## Observations\n\n- [fact] The kiln has two shelves.\n",
        "domain": "kilns", "preview": True,
    })
    unfiled = _call(vault, "create_note", {**_decision_note("Unfiled kiln choice", "Fire on Sundays."), "preview": True})

    assert "possible_supersedes" not in fact
    assert "possible_supersedes" not in unfiled


def test_the_list_holds_three_at_most_and_never_a_rule_already_replaced(vault: Path) -> None:
    _taxonomy(vault)
    for index in range(1, 5):
        _page(vault, f"kiln-rule-{index}", "topics: [kilns]\n", f"- [decision] Kiln rule number {index} says fire at cone {index} ^rule\n")
    _page(
        vault, "kiln-retired", "topics: [kilns]\n",
        "- [decision] The old kiln rule fires at cone zero ^old\n\n- [decision] The new kiln rule fires at cone six ^new\n\n"
        "## Decision\n- id: newer\n- relations: supersedes: [[#old]]\n\nKiln rule fires at cone seven.\n",
    )
    _ready(vault)

    reply = _call(vault, "create_note", {**_decision_note("Kiln cone", "Fire the kiln at cone five.", domain="kilns"), "preview": True})

    lines = [item["line"] for item in reply["possible_supersedes"]]
    assert len(lines) == 3
    assert "The old kiln rule fires at cone zero" not in lines


def test_a_non_empty_list_comes_with_the_step_to_take_and_an_empty_one_does_not(vault: Path) -> None:
    """A reply that only listed the earlier choice left the agent asking the person for a go-ahead instead of superseding."""
    page = _kiln_vault(vault)

    observed = _call(vault, "add_observation", {
        "note": page, "category": "decision", "text": "Weekends are allowed with a sitter present.", "preview": True,
    })
    saved = _call(vault, "create_note", _decision_note("Kiln weekend firing", "Fire on any day with a sitter present.", domain="kilns"))
    unrelated = _call(vault, "create_note", _decision_note("Bean bed", "Plant the beans in the east bed.", domain="garden"))

    # The step leads the reply's own next action, which a save already carries, and stands alone where it has none.
    assert "supersede_observation" in saved["next_action"] and saved["next_action"] != supersession_candidates.NEXT_STEP
    assert observed["next_action"] == supersession_candidates.NEXT_STEP
    assert "possible_supersedes" not in unrelated
    assert "supersede_observation" not in str(unrelated.get("next_action"))


def test_the_list_leads_with_the_rule_that_shares_the_save_s_words(vault: Path) -> None:
    """The agent reads the first candidate first; recall's own order puts the rule that the new choice is about at the top."""
    _taxonomy(vault)
    _page(vault, "kiln-bisque", "topics: [kilns]\n", f"- [decision] {OTHER} ^bisque\n")
    _page(vault, "kiln-glaze", "topics: [kilns]\n", f"- [decision] {EARLIER} ^glaze\n")
    _ready(vault)

    reply = _call(vault, "create_note", {
        **_decision_note("Kiln weekend firing", "The kiln fires glaze loads on any day with a sitter present.", domain="kilns"),
        "preview": True,
    })

    assert [item["line"] for item in reply["possible_supersedes"]] == [EARLIER, OTHER]


def test_a_subject_that_cannot_be_read_says_it_was_not_checked(vault: Path, monkeypatch: Any) -> None:
    """A read that failed gave a reply with no list and no warning, which the agent took as no earlier choice in force."""
    _kiln_vault(vault)

    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(context_catalogue.ContextCatalogue, "entries_sharing", unreadable)
    note = _decision_note("Kiln weekend firing", "Fire on any day with a sitter present.", domain="kilns")

    preview = _call(vault, "create_note", {**note, "preview": True})
    saved = _call(vault, "create_note", note)

    for reply in (preview, saved):
        assert "possible_supersedes" not in reply
        assert supersession_candidates.UNCHECKED_WARNING in reply["warnings"]
    assert saved["path"], "the save itself still lands"


def test_a_preview_the_store_retries_still_lists_the_candidates(vault: Path, monkeypatch: Any) -> None:
    """A store retry ran the preview's body a second time, and the reply it returned held neither the list nor a warning."""
    _kiln_vault(vault)
    first_attempt = supersession_candidates.read_preview

    def retried(command: str, root: Any) -> Any:
        first_attempt(command, root)  # the attempt whose commit moved; its result is discarded
        return first_attempt(command, root)

    monkeypatch.setattr(supersession_candidates, "read_preview", retried)
    note = _decision_note("Kiln weekend firing", "Fire on any day with a sitter present.", domain="kilns")

    preview = _call(vault, "create_note", {**note, "preview": True})

    assert [item["line"] for item in preview["possible_supersedes"]] == [EARLIER]


def test_a_restricted_caller_gets_one_answer_whatever_the_subject_holds(
    vault: Path, tmp_path: Path, monkeypatch: Any,
) -> None:
    """A preview warned in a domain that held only withheld pages and was silent in an empty one, so the warning told
    a connector that withheld pages exist. A visible rule, a withheld one and none now read the same."""
    page = _kiln_vault(vault)
    _write(vault, f"{KB}/_Schema/source-taxonomy.yaml", "schema_version: 1\ndomains:\n" + "".join(
        f"  {name}: {{label: {name}, path_label: {name}}}\n" for name in ("kilns", "garden", "cellar")
    ))
    hidden = _page(vault, "garden-rule", "topics: [garden]\n", "- [decision] Water the beds at dawn ^dawn\n")
    _ready(vault)
    _withhold(vault, hidden, ceiling=egress.LEVEL_NONE)
    writer = grant_writer(
        vault, tmp_path, monkeypatch, writable_paths=["Notes/Inbox/**"], capture_paths=[f"{KB}/Notes/Inbox"],
        assign_public_vocabulary=True,
    )("external")
    monkeypatch.setattr(supersession_candidates, "_read", lambda *_args: pytest.fail("the subject was read"))

    replies = []
    for preview in (True, False):
        for domain in ("kilns", "garden", "cellar"):
            note = _decision_note(f"A choice for {domain}", "Do it on any day with a sitter present.", domain=domain)
            replies.append(_call(vault, "create_note", {**note, **({"preview": True} if preview else {})}, caller=writer))

    for reply in replies:
        assert supersession_candidates.KEY not in reply
        assert reply["warnings"].count(supersession_candidates.UNCHECKED_WARNING) == 1
    # A receipt names a released page by the hash of its bytes, never by its path.
    assert hashlib.sha256((vault / page).read_bytes()).hexdigest() not in _released(vault)


def _released(vault: Path) -> list[str]:
    """The content hash of each page that a disclosure receipt records as released, in receipt order."""
    return [
        outcome["content_hash"]
        for record in _receipt_records(vault) if record["event_type"] == "disclosure"
        for outcome in record["outcomes"] if outcome.get("decision") == "released"
    ]


def _listed_for(vault: Path, caller: Any, save: dict[str, Any]) -> dict[str, Any] | None:
    """The additions a save would get as `caller`, without the save: the read, then the checks the reply passes."""
    with principal.request_scope(caller), principal.invocation_scope():
        reading = supersession_candidates.read(vault, "remember", save)
        return None if reading is None else reading.reply("remember", save)


def test_a_page_the_caller_may_not_read_is_never_listed_and_the_owner_still_sees_it(vault: Path) -> None:
    """A restricted connector learned a hidden decision's text from the list that its own save returned."""
    page = _kiln_vault(vault)
    _withhold(vault, page, ceiling=egress.LEVEL_NONE)
    save = {
        "title": "Kiln weekend firing", "note_type": "insight", "topics": ["kilns"],
        "content": "## Observations\n\n- [decision] Fire on any day with a sitter present.\n",
    }

    guest = _listed_for(vault, _external(), save)
    owner = _listed_for(vault, principal.owner_principal(surface="mcp"), save)

    assert guest == {"warnings": [supersession_candidates.UNCHECKED_WARNING]}
    assert [item["line"] for item in owner["possible_supersedes"]] == [EARLIER]


def test_a_rule_line_holding_a_credential_is_blocked_in_the_list_as_it_is_in_recall(vault: Path) -> None:
    """The list is built after the reply's own filter ran, so a secret in an earlier rule went out in the save's reply."""
    secret = _token()
    _taxonomy(vault)
    _page(vault, SUBJECT_PAGE, "topics: [kilns]\n", f"- [decision] The kiln controller logs in with {secret} ^weekdays\n")
    _ready(vault)

    reply = _call(vault, "create_note", {**_decision_note("Kiln login", "Rotate the kiln controller login monthly.", domain="kilns"), "preview": True})

    assert secret not in json.dumps(reply)


def test_a_credential_that_straddles_the_line_cut_is_blocked_whole(vault: Path) -> None:
    """The filter matches whole tokens, so a line cut before it ran left most of a token that began just inside the cut."""
    secret = _token()
    # The token starts at character 204 of the rule, so the 240-character cut falls inside it.
    rule = "x" * 203 + f" {secret} and the rest of the rule runs on well past the cut"
    assert rule.index(secret) == 204 and rule.index(secret) + len(secret) > supersession_candidates.MAX_LINE_CHARS - 1
    _taxonomy(vault)
    _page(vault, SUBJECT_PAGE, "topics: [kilns]\n", f"- [decision] {rule} ^weekdays\n")
    _ready(vault)

    reply = _call(vault, "create_note", {**_decision_note("Kiln login", "Rotate the kiln controller login monthly.", domain="kilns"), "preview": True})

    assert reply["possible_supersedes"], "the rule is still listed"
    assert secret[:12] not in json.dumps(reply)


def test_a_subject_with_more_pages_than_one_read_covers_says_it_was_only_partly_checked(vault: Path) -> None:
    """The oldest page of a busy subject fell outside the read, and the reply showed an empty list as if none existed."""
    _taxonomy(vault)
    _page(vault, "kiln-oldest-rule", "topics: [kilns]\nupdated: 2020-01-01\n", f"- [decision] {EARLIER} ^weekdays\n")
    for index in range(supersession_candidates.MAX_SUBJECT_PAGES + 5):
        _page(vault, f"kiln-fact-{index}", "topics: [kilns]\nupdated: 2024-06-01\n", f"- [fact] The kiln has {index} shelves ^shelves\n")
    _ready(vault)

    reply = _call(vault, "create_note", {**_decision_note("Kiln cone", "Fire the kiln at cone five.", domain="kilns"), "preview": True})

    assert "possible_supersedes" not in reply
    assert supersession_candidates.UNCHECKED_WARNING in reply["warnings"]


def _busy_subject(vault: Path, pages: int = 30) -> dict[str, Any]:
    """A subject with many rules, one old one about the save's own matter, and that save."""
    _taxonomy(vault)
    _page(vault, "kiln-oldest-rule", "topics: [kilns]\nupdated: 2020-01-01\n", f"- [decision] {EARLIER} ^weekdays\n")
    for index in range(pages):
        _page(vault, f"kiln-stock-{index}", "topics: [kilns]\nupdated: 2024-06-01\n", f"- [decision] Order clay batch {index} from the depot ^order\n")
    _ready(vault)
    return {
        "title": "Weekend firing", "note_type": "insight", "topics": ["kilns"],
        "content": "## Observations\n\n- [decision] The kiln fires glaze loads on weekdays and weekends.\n",
    }


def _count_parses(monkeypatch: Any, wait: float = 0.0) -> list[str]:
    parsed: list[str] = []
    build = semantic_contract.build_page_state

    def counting(root: Path, path: str, *args: Any, **kwargs: Any) -> Any:
        parsed.append(path)
        time.sleep(wait)
        return build(root, path, *args, **kwargs)

    monkeypatch.setattr(semantic_contract, "build_page_state", counting)
    return parsed


def test_a_busy_subject_opens_only_its_best_pages_and_still_lists_the_old_rule_that_matches(vault: Path, monkeypatch: Any) -> None:
    """A save waited while every page of its subject was parsed, for a list of three."""
    save = _busy_subject(vault)
    parsed = _count_parses(monkeypatch)

    reply = _listed_for(vault, principal.owner_principal(surface="mcp"), save)

    assert reply is not None and reply["possible_supersedes"][0]["line"] == EARLIER
    assert "warnings" not in reply
    assert len(parsed) <= supersession_candidates.MAX_OPENED_PAGES


def test_a_rule_saved_a_moment_ago_is_listed_before_the_catalogue_folds_it(vault: Path) -> None:
    """Two decisions saved in a row in a new domain: the second said nothing of the first until a later fold."""
    _kiln_vault(vault)
    first = "Water the garden on weekdays only."
    _call(vault, "create_note", _decision_note("Garden first", first, domain="garden"))
    assert context_catalogue.ContextCatalogue(vault).entries_by_id([f"{KB}/Notes/Insights/Garden first.md"]) == ()
    at_once = _call(vault, "create_note", {**_decision_note("Garden", "Water it any day.", domain="garden"), "preview": True})
    assert at_once.get("possible_supersedes") or supersession_candidates.UNCHECKED_WARNING in at_once["warnings"]
    lexstore.ensure_fresh(vault)

    second = _decision_note("Garden second", "Water the garden any day.", domain="garden")
    replies = [_call(vault, "create_note", {**second, "preview": True}), _call(vault, "create_note", second)]

    for reply in replies:
        assert [item["line"] for item in reply["possible_supersedes"]] == [first]


def test_changes_that_cannot_be_named_make_the_subject_partly_checked_and_never_silent(vault: Path, monkeypatch: Any) -> None:
    _kiln_vault(vault)
    monkeypatch.setattr(context_catalogue, "_CHECKPOINTS", {})

    empty = _call(vault, "create_note", {**_decision_note("Garden", "Water the garden any day.", domain="garden"), "preview": True})
    held = _call(vault, "create_note", {**_decision_note("Kiln", "Fire the kiln any day.", domain="kilns"), "preview": True})

    assert supersession_candidates.UNCHECKED_WARNING in empty["warnings"]
    assert [item["line"] for item in held["possible_supersedes"]] == [EARLIER]
    assert supersession_candidates.PARTIAL_WARNING in held["warnings"]


def test_a_retry_of_a_save_that_landed_lists_nothing_and_says_so(vault: Path) -> None:
    """A retry read its subject after the commit and told the agent to supersede its own rule, also when the save had
    rewritten a link in it, so that its text no longer matched."""
    _kiln_vault(vault)
    surface = public_surface.public_surface()
    page = next(vault.rglob("*.md")).stem
    command, leaf = surface.resolve(
        "create_note", _decision_note("Kiln weekend firing", f"Fire per [[{page}]] on any day.", domain="kilns"),
        commands.PRODUCT_COMMANDS, strict=False, passthrough=frozenset(),
    )
    leaf["idempotency_key"] = "kiln-rule-1"
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        first = invoke_command(command, vault, **leaf)
        lexstore.ensure_fresh(vault)
        retry = invoke_command(command, vault, **leaf)

    assert [item["line"] for item in first["possible_supersedes"]] == [EARLIER]
    assert retry["replayed"] is True
    assert "possible_supersedes" not in retry
    assert supersession_candidates.UNCHECKED_WARNING in retry["warnings"]


@pytest.mark.parametrize(("resent", "committed"), [(False, None), (True, False)])
def test_the_admission_and_not_the_reply_says_that_a_save_is_a_resend(
    vault: Path, resent: bool, committed: bool | None,
) -> None:
    """The first reply of a slow save looked like a resend's and lost its list. A resend whose receipt was not
    settled said `committed: false` after its save landed, and told the agent to supersede its own rule."""
    _kiln_vault(vault)
    surface = public_surface.public_surface()
    command, leaf = surface.resolve(
        "create_note", _decision_note("Kiln weekend firing", "Fire on any day.", domain="kilns"),
        commands.PRODUCT_COMMANDS, strict=False, passthrough=frozenset(),
    )
    with (
        principal.request_scope(principal.owner_principal(surface="mcp")), principal.invocation_scope(),
        supersession_candidates.serving(command, (vault,), leaf, leaf) as additions,
    ):
        if resent:
            write_intake._note_resend()
        extra = additions({"queued_write": {"ref": "evermatter://write/1"}, "committed": committed})

    if resent:
        assert extra == {"warnings": [supersession_candidates.UNCHECKED_WARNING]}
    else:
        assert [item["line"] for item in extra["possible_supersedes"]] == [EARLIER]


def test_the_time_limit_holds_for_a_save_that_carries_no_deadline(vault: Path, monkeypatch: Any) -> None:
    """The limit applied only under a request's own budget, so a slow read held the save for as long as it took."""
    save = _busy_subject(vault)
    _listed_for(vault, principal.owner_principal(surface="mcp"), save)
    _count_parses(monkeypatch, wait=0.2)
    monkeypatch.setattr(supersession_candidates, "MAX_SECONDS", SHIPPED_SECONDS)
    assert request_budget.current() is None

    started = time.monotonic()
    reply = _listed_for(vault, principal.owner_principal(surface="mcp"), save)
    elapsed = time.monotonic() - started

    assert reply == {"warnings": [supersession_candidates.UNCHECKED_WARNING]}
    # Read whole, the twelve pages alone would sleep for 2.4 s.
    assert elapsed < 1.5


def test_a_very_large_subject_is_read_to_its_cap_in_the_window_and_says_it_was_only_partly_checked(
    vault: Path, monkeypatch: Any
) -> None:
    """A subject of thousands of pages loaded every one of them before it kept the newest, and overran the save's window."""
    _taxonomy(vault)
    _built(vault).close()
    size = 20_000
    with closing(sqlite3.connect(context_catalogue.ContextCatalogue(vault).path)) as conn, conn:
        for index in range(size):
            entry = context_catalogue.Entry(
                entry_id=f"synthetic-{index}", kind=context_catalogue.KIND_NOTE, anchor_kind="",
                path=f"{KB}/Notes/Insights/kiln-{index}.md", ref=None, title=f"Kiln {index}", description="",
                description_origin="", status="active", lifecycle_class=None, activity=f"2024-{index:06d}",
                thread_key="", thread_order="", source_signature="synthetic", topics=("kilns",),
            )
            context_catalogue._insert_entry(conn, entry, entry.digest())
    loaded: list[int] = []
    load = context_catalogue._load

    def counting_load(conn: sqlite3.Connection, **kwargs: Any) -> Any:
        loaded.append(len(kwargs.get("ids") or ()))
        return load(conn, **kwargs)

    monkeypatch.setattr(context_catalogue, "_load", counting_load)
    save = {
        "title": "Kiln cone", "note_type": "insight", "topics": ["kilns"],
        "content": "## Observations\n\n- [decision] Fire the kiln at cone five.\n",
    }

    started = time.monotonic()
    with request_budget.bound_to(30):
        reply = _listed_for(vault, principal.owner_principal(surface="mcp"), save)
    elapsed = time.monotonic() - started

    assert reply is not None and supersession_candidates.UNCHECKED_WARNING in reply["warnings"]
    # The cap is 200: one more full chunk past it is the most that the read may have loaded of 20,000.
    assert sum(loaded) <= supersession_candidates.MAX_SUBJECT_PAGES + 2 * context_catalogue.SHARING_CHUNK
    assert elapsed < 1.0


def test_the_read_names_the_pages_of_the_subject_without_loading_every_catalogue_entry(vault: Path, monkeypatch) -> None:
    """A save paid for a scan of the whole catalogue and its topic join, whatever its subject."""
    _kiln_vault(vault)
    _page(vault, "garden-rule", "topics: [garden]\n", "- [decision] Water the beds at dawn ^dawn\n")
    _ready(vault)

    def whole_catalogue(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the read loaded every catalogue entry")

    monkeypatch.setattr(context_catalogue.ContextCatalogue, "entries", whole_catalogue)

    reply = _call(vault, "create_note", {**_decision_note("Kiln cone", "Fire the kiln at cone five.", domain="kilns"), "preview": True})

    assert [item["line"] for item in reply["possible_supersedes"]] == [EARLIER]


def test_a_save_queued_behind_a_long_write_returns_the_candidates_in_its_receipt(vault: Path, managers, drainer) -> None:
    """A busy vault queued the save and the agent got a receipt with no list, so the earlier decision stayed in force."""
    _writer, holder = managers
    _kiln_vault(vault)
    kwargs = {
        "content": "# Kiln weekend firing\n\n## Observations\n\n- [decision] Fire on any day with a sitter present.\n",
        "title": "Kiln weekend firing", "slug": "kiln-weekend-firing", "suggestions": False, "topics": ["kilns"],
    }
    validation = op_remember(vault, validate_only=True, **kwargs)
    kwargs.update(
        draft_id=validation["draft_id"], draft_hash=validation["draft_hash"], draft_token=validation["draft_token"],
        relation_disposition="reviewed_none", relation_review_hash=validation["draft_hash"],
        relation_review_reason="No honest relation exists in the isolated fixture.",
    )

    with _Hold(holder, vault):
        receipt = _send(_command("remember"), vault, kwargs)
        waiting = _send(_command("remember"), vault, kwargs)

    assert receipt["state"] == "queued"
    assert "possible_supersedes" not in waiting
    assert supersession_candidates.UNCHECKED_WARNING in waiting["warnings"]
    assert [item["line"] for item in receipt["possible_supersedes"]] == [EARLIER]

    # A retry of the save once it landed from the queue read its own rule and told the agent to supersede it.
    ref = receipt["queued_write"]["ref"]
    _wait_for_state(vault, ref, "applied")
    lexstore.ensure_fresh(vault)
    landed = _send(_command("remember"), vault, kwargs)
    with write_intake._write(vault, create=False) as database:
        database.execute("UPDATE intake SET state = 'failed', error_code = ? WHERE id = ?",
                         (write_intake_access.CONFIRMED_CLEANUP, ref.removeprefix(write_intake.REF_PREFIX)))
    landed_with_a_failed_follow_up = _send(_command("remember"), vault, kwargs)
    for resend, state in ((landed, "applied"), (landed_with_a_failed_follow_up, "failed")):
        assert resend["queued_write"] == {**resend["queued_write"], "ref": ref, "state": state}
        assert "possible_supersedes" not in resend
        assert supersession_candidates.UNCHECKED_WARNING in resend["warnings"]
