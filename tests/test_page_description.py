"""What a stored page description is made of, and when every description is made again.

A list right under its heading describes its page, a contact line never does, and a changed contact role
reaches the descriptions of pages whose bytes did not change.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page, _write

from evermatter import context_catalogue as cc
from evermatter import context_roles, working_set_runtime

PEOPLE = "Knowledge Base/Entities/People"
PHONE = "555-0142"


def _descriptions(vault: Path) -> dict[str, str]:
    with closing(cc.ContextCatalogue(vault)) as catalogue:
        return {entry.path.rsplit("/", 1)[-1].removesuffix(".md"): entry.description for entry in catalogue.entries()}


def _described(vault: Path, body: str) -> str:
    """The description of a page whose whole text below its frontmatter is `body`."""
    _write(vault, "Knowledge Base/Notes/Insights/shed.md", f"---\ntype: insight\nstatus: active\n---\n\n{body}")
    _built(vault)
    return _descriptions(vault)["shed"]


def _person(vault: Path, gap: str) -> None:
    _write(
        vault, f"{PEOPLE}/Maren Holt.md",
        "---\ntype: entity\nentity_type: person\nstatus: active\ncreated: 2026-09-01\nupdated: 2026-09-01\n---\n\n"
        f"# Maren Holt\n{gap}- [contact] Maren Holt phone is {PHONE}\n- [fact] Maren Holt teaches the weaving class\n",
    )


def _contact_role(vault: Path, *categories: str) -> None:
    path = context_roles.override_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"schema_version: 1\nroles:\n  contact:\n    add_categories: [{', '.join(categories)}]\n", encoding="utf-8"
    )
    context_roles.clear_cache()


def test_a_list_right_under_its_heading_describes_the_page(vault: Path) -> None:
    assert _described(vault, "# Shed\n- [fact] The shed is cedar\n- [fact] It was painted in spring\n") == (
        "[fact] The shed is cedar - [fact] It was painted in spring"
    )
    assert _described(vault, "# Shed\n## Walls\nCedar boards.\n## Roof\nFelt.\n") == "Cedar boards."


def test_what_a_heading_hid_stays_out_of_the_description(vault: Path) -> None:
    """The rows under a heading that belong to the unit language say nothing of the page, and fenced text is no heading."""
    assert _described(vault, "# Shed\n\n## Decision\n- id: walls\n- as_of: 2026-05-01\n\nCedar oil, not paint.\n") == (
        "Cedar oil, not paint."
    )
    assert _described(vault, "# Shed\n```sh\n# mix\nstir\n```\n") == "```sh # mix stir ```"


@pytest.mark.parametrize("contact", [
    f"- [contact] Phone {PHONE}\n",
    f"- [fact, contact] Phone {PHONE}\n",
    f"- [contact] Phone\n  {PHONE}\n",
    f"- [contact] Phone\nis {PHONE}\n",
    f"- [contact] Phone\n\n  {PHONE}\n",
    f"- [contact] Phone\n  - home {PHONE}\n",
    f"## Contact\nPhone {PHONE}\n### Home\n{PHONE}\n## Work\n",
    f"## Decision\n- category: contact\n\nPhone {PHONE}\n\n## Work\n",
])
@pytest.mark.parametrize("gap", ["", "\n"], ids=["under-the-heading", "after-a-blank-line"])
def test_a_contact_line_never_describes_its_page(vault: Path, gap: str, contact: str) -> None:
    assert _described(vault, f"# Shed keeper\n{gap}{contact}- [fact] Keeps the shed\n") == "[fact] Keeps the shed"


@pytest.mark.parametrize("gap", ["", "\n"], ids=["under-the-heading", "after-a-blank-line"])
def test_a_reply_about_something_else_never_shows_the_phone_number(vault: Path, gap: str) -> None:
    _person(vault, gap)
    _page(vault, "loom-repair", body="The loom needs a new warp beam before the weaving class.\n")
    _built(vault)

    packet = _activate(vault, turn="What does Maren Holt teach in the weaving class?")

    assert "Maren Holt" in packet["user_summary"]
    assert "teaches the weaving class" in json.dumps(packet)
    assert PHONE not in json.dumps(packet)


def test_a_category_that_joins_the_contact_role_leaves_every_description_once(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _page(vault, "shed", body=f"- [reach] Ring {PHONE}\n- [fact] Keeps the shed\n")
    _built(vault).close()
    assert PHONE in _descriptions(vault)["shed"]
    _contact_role(vault, "reach")

    folded: list[str] = []
    fold = cc._Fold._fold_path
    monkeypatch.setattr(cc._Fold, "_fold_path", lambda self, rel: (folded.append(rel), fold(self, rel))[1])
    for _ in range(2):
        _state, catalogue, _stale = cc.ensure(vault)
        assert catalogue is not None
        catalogue.close()

    assert _descriptions(vault)["shed"] == "[fact] Keeps the shed"
    assert len(folded) == len(set(folded)) and any(rel.endswith("/shed.md") for rel in folded)


def _written_by_an_older_release(vault: Path, *names: str) -> None:
    """Rows as a release without the mark leaves them: the old text, and nothing that says how it was made."""
    with sqlite3.connect(cc.sidecar_path(vault)) as conn:
        for name in names:
            conn.execute(
                "UPDATE entries SET description = 'as it was', entry_digest = 'before', described_by = '' WHERE path LIKE ?",
                (f"%/{name}.md",),
            )


def _pass(vault: Path) -> int:
    """The whole pass, one job after the other on this thread. How many jobs it took."""
    jobs = 1
    while cc._describe_batch(vault):
        jobs += 1
    return jobs


def test_old_descriptions_are_served_as_current_rows_while_a_background_pass_makes_them_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update must not empty the catalogue, no request may pay for reading every page, and a restricted caller,
    who abstains while the listing lags, must not wait for it."""
    _page(vault, "shed", body="- [fact] Keeps the shed\n")
    _built(vault).close()
    assert cc.keep_current(vault)
    with closing(cc.ContextCatalogue(vault)) as catalogue:
        stamp = catalogue.freshness_stamp()
    _written_by_an_older_release(vault, "shed")
    scheduled: list[Path] = []
    with monkeypatch.context() as managed:
        managed.setattr(cc, "_managed", lambda: True)
        managed.setattr(cc, "_schedule_descriptions", scheduled.append)
        managed.setattr(cc, "_advance_delta", lambda *_arguments, **_options: False)
        state, catalogue, unlisted = cc.ensure_unlisted(vault, freshness_stamp=stamp or "fresh", abstains_on_lag=True)
    assert catalogue is not None
    catalogue.close()
    assert (state, unlisted, scheduled) == (cc.READY, False, [vault.absolute()])
    assert _descriptions(vault)["shed"] == "as it was"

    assert cc.keep_current(vault)

    assert _descriptions(vault)["shed"] == "[fact] Keeps the shed"


def test_a_stopped_pass_goes_on_where_it_ended_and_a_new_page_does_not_wait_for_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"loom-{number}" for number in range(5)]
    for name in names:
        _page(vault, name, body=f"- [fact] The {name} weaves\n")
    _built(vault).close()
    assert cc.keep_current(vault)
    _written_by_an_older_release(vault, *names)
    monkeypatch.setattr(cc, "DESCRIBE_BATCH", 2)
    folded: list[str] = []
    fold = cc._Fold._fold_path

    class Stopped(BaseException):
        pass

    def once(self: cc._Fold, rel: str) -> None:
        if len(folded) == 3:
            raise Stopped
        folded.append(rel)
        fold(self, rel)

    monkeypatch.setattr(cc._Fold, "_fold_path", once)
    with pytest.raises(Stopped):
        _pass(vault)
    assert sum(text == "as it was" for text in _descriptions(vault).values()) == 3  # one batch of two is kept

    monkeypatch.setattr(cc._Fold, "_fold_path", lambda self, rel: (folded.append(rel), fold(self, rel))[1])
    folded.clear()
    _page(vault, "shed", body="- [fact] Keeps the shed\n")
    new = "Knowledge Base/Notes/Insights/shed.md"
    assert cc.fold_paths(vault, [new])["folded"] == 1  # a named fold is not refused while descriptions are old
    assert _descriptions(vault)["shed"] == "[fact] Keeps the shed"
    _pass(vault)
    assert "as it was" not in _descriptions(vault).values()
    assert len(folded) == 1 + 3  # the new page, and only the three that the stopped pass left

    folded.clear()
    _pass(vault)
    assert folded == []


def test_another_job_of_the_background_slot_waits_for_one_batch_and_not_for_the_pass(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save needs the vault's one slot for its index build and its fold. Runs the real scheduler."""
    names = [f"loom-{number}" for number in range(8)]
    for name in names:
        _page(vault, name, body=f"- [fact] The {name} weaves\n")
    _built(vault).close()
    assert cc.keep_current(vault)
    _written_by_an_older_release(vault, *names)
    monkeypatch.setattr(cc, "DESCRIBE_BATCH", 2)
    root = vault.absolute()
    events: list[str] = []
    fold = cc._Fold._fold_path

    def folded(self: cc._Fold, rel: str) -> None:
        if not events:
            working_set_runtime._schedule_build(root, job=lambda: events.append("save"), label="a save", cold=True)
        events.append(rel)
        fold(self, rel)

    monkeypatch.setattr(cc._Fold, "_fold_path", folded)
    cc._schedule_descriptions(root)
    until = time.monotonic() + 30
    while time.monotonic() < until and (slot := working_set_runtime._BUILDS.get(root)) is not None:
        slot.join(0.1)

    assert events.index("save") == 2 and len(events) == 1 + len(names)
    assert "as it was" not in _descriptions(vault).values()


def test_a_manifest_that_the_catalogue_holds_as_a_note_ends_the_pass(vault: Path) -> None:
    """The named fold drops a manifest's name, so such a row would stay old and every request would ask for a pass."""
    _write(
        vault, "Knowledge Base/Notes/Insights/_collection.md",
        "---\ntype: insight\nstatus: active\n---\n\n# Shed\n- [fact] Keeps the shed\n",
    )
    _built(vault).close()
    assert cc.keep_current(vault)
    with sqlite3.connect(cc.sidecar_path(vault)) as conn:
        assert conn.execute("UPDATE entries SET described_by = '' WHERE path LIKE '%_collection.md'").rowcount == 1
    _pass(vault)
    with closing(cc.ContextCatalogue(vault)) as catalogue:
        assert not catalogue.has_old_descriptions()


def test_a_new_mark_alone_changes_nothing_that_a_reader_sees(vault: Path) -> None:
    _page(vault, "shed", body="- [fact] Keeps the shed\n")
    _built(vault).close()
    assert cc.keep_current(vault)
    with sqlite3.connect(cc.sidecar_path(vault)) as conn:
        conn.execute("UPDATE entries SET described_by = 'another'")
    with closing(cc.ContextCatalogue(vault)) as catalogue:
        before = catalogue.generation()
        assert catalogue.has_old_descriptions()
    _pass(vault)
    with closing(cc.ContextCatalogue(vault)) as catalogue:
        assert (catalogue.generation(), catalogue.has_old_descriptions()) == (before, False)


def test_a_page_that_cannot_be_read_does_not_keep_the_pass_going(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _page(vault, "shed", body="- [fact] Keeps the shed\n")
    _page(vault, "barn", body="- [fact] Keeps the barn\n")
    _built(vault).close()
    assert cc.keep_current(vault)
    _written_by_an_older_release(vault, "shed", "barn")
    tried: list[str] = []
    fold = cc._Fold._fold_path

    def unreadable(self: cc._Fold, rel: str) -> None:
        tried.append(rel)
        if not rel.endswith("/barn.md"):
            fold(self, rel)

    monkeypatch.setattr(cc._Fold, "_fold_path", unreadable)
    _pass(vault)
    assert sorted(rel.rsplit("/", 1)[-1] for rel in tried) == ["barn.md", "shed.md"]


@pytest.mark.parametrize("broken", ["roles: [", "schema_version: 1\nroles: 7\n", "- nothing\n"])
def test_a_broken_role_file_neither_brings_a_number_back_nor_costs_a_pass(vault: Path, broken: str) -> None:
    _page(vault, "shed", body=f"- [reach] Ring {PHONE}\n- [fact] Keeps the shed\n")
    _contact_role(vault, "reach")
    _built(vault).close()
    assert cc.keep_current(vault)
    assert _descriptions(vault)["shed"] == "[fact] Keeps the shed"

    context_roles.override_path(vault).write_text(broken, encoding="utf-8")
    context_roles.clear_cache()
    with closing(cc.ContextCatalogue(vault)) as catalogue:
        assert not catalogue.has_old_descriptions()
    _page(vault, "shed", body=f"- [reach] Ring {PHONE} now\n- [fact] Keeps the shed dry\n")
    assert cc.keep_current(vault)
    assert _descriptions(vault)["shed"] == "[fact] Keeps the shed dry"


@pytest.mark.parametrize("after", ["---\n\nCedar boards.\n", "***\nCedar boards.\n", "> Cedar boards.\n"])
def test_a_contact_item_ends_where_another_block_starts(vault: Path, after: str) -> None:
    text = _described(vault, f"# Shed\n- [contact] Ring {PHONE}\n{after}")
    assert "Cedar boards." in text and PHONE not in text


def test_a_page_named_after_a_contact_category_keeps_its_description(vault: Path) -> None:
    assert _described(vault, f"# Contact\nHow the club reaches its members.\n\n## Contact\nRing {PHONE}\n") == (
        "How the club reaches its members."
    )
