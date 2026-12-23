"""What a stored page description is made of, and when every description is made again.

A list right under its heading describes its page, a contact line never does, and a changed contact role
reaches the descriptions of pages whose bytes did not change.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page, _write

from evermatter import context_catalogue as cc
from evermatter import context_roles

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


def test_a_catalogue_from_before_this_basis_keeps_serving_until_a_background_fold(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update must not empty the catalogue, and no request may pay for reading every page."""
    _page(vault, "shed", body="- [fact] Keeps the shed\n")
    _built(vault).close()
    with sqlite3.connect(cc.sidecar_path(vault)) as conn:
        conn.execute("UPDATE entries SET description = 'as it was', entry_digest = 'before'")
        conn.execute("DELETE FROM catalogue_meta WHERE key = 'description_basis'")
    scheduled: list[Path] = []
    with monkeypatch.context() as managed:
        managed.setattr(cc, "_managed", lambda: True)
        managed.setattr(cc, "_schedule", lambda root, *_arguments, **_options: scheduled.append(root))
        state, catalogue, unlisted = cc.ensure_unlisted(vault, freshness_stamp="fresh")
    assert (state, unlisted, scheduled) == (cc.READY, True, [vault.absolute()])
    assert catalogue is not None and catalogue.built()
    catalogue.close()
    assert _descriptions(vault)["shed"] == "as it was"

    assert cc.keep_current(vault)

    assert _descriptions(vault)["shed"] == "[fact] Keeps the shed"
