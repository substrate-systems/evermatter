"""Recall leads to the newest state of a capability, never to a revision that the vault has replaced."""
from __future__ import annotations

from pathlib import Path

from test_activate_context_maps import _activate
from test_context_catalogue import _built, _write
from test_working_set_index import _seed_structure

from evermatter import find, lexstore

EP = "Knowledge Base/Sources/Episodes"


def _name(day: str, order: str, group: str, digest: str, slug: str) -> str:
    return f"{day}-{slug}-{group}-{order}-{digest}"


def _episode(
    vault: Path, name: str, *, title: str, key: str, when: str, summary: str, body: str, successor: str | None = None,
) -> str:
    retired = f"status: superseded\nsuperseded_by:\n  - \"[[Sources/Episodes/{successor}]]\"\n" if successor else ""
    path = f"{EP}/{name}.md"
    _write(vault, path, (
        f"---\ntype: source\nsource_type: episode\ntitle: {title}\ncaptured: {when}\n"
        f"summary: {summary}\nepisode: {key}\nclient: codex\n{retired}---\n\n# {title}\n\n{body}\n"
    ))
    return path


def _thread(
    vault: Path, *, slug: str, title: str, group: str, key: str, day: str, revisions: int,
    working: tuple[str, str], settled: tuple[str, str],
) -> tuple[list[str], str]:
    """A session thread of `revisions` revisions: every one but the last replaced by the next."""
    names = [
        _name(day, f"{day.replace('-', '')}t{hour:02d}0000000000", group, f"{hour:08x}", slug)
        for hour in range(1, revisions + 1)
    ]
    retired = [
        _episode(vault, name, title=title, key=key, when=f"{day}T{hour:02d}:00:00Z",
                 summary=working[0], body=working[1], successor=names[hour])
        for hour, name in enumerate(names[:-1], 1)
    ]
    live = _episode(vault, names[-1], title=title, key=key, when=f"{day}T{revisions:02d}:00:00Z",
                    summary=settled[0], body=settled[1])
    return retired, live


def _connector(vault: Path) -> tuple[list[str], str]:
    return _thread(
        vault, slug="larkfield-harbourline-connector", title="Larkfield Harbourline connector",
        group="ep0123456789ab", key="ep-0123456789ab0123456789ab01234567", day="2026-03-02", revisions=20,
        working=("Harbourline connector work in progress.",
                 "Larkfield Harbourline connector: Harbourline connector checks run, the connector is pending."),
        settled=("Harbourline connector delivered; only the live pilot remains.",
                 "Delivered and released. Only the live pilot remains, and it waits for the customer's access. "
                 + "The review, the release notes and the follow-up list are closed. " * 12),
    )


def _ready(vault: Path) -> None:
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    find.shared_resolver(vault)


def _leads(packet: dict) -> list[str]:
    return [item["source_ref"] for item in packet["task_context"]["candidates"]]


def test_a_named_capability_leads_to_its_newest_revision_and_no_replaced_one(vault: Path) -> None:
    _seed_structure(vault)
    retired, live = _connector(vault)
    _ready(vault)

    packet = _activate(vault, turn="Does Larkfield have a Harbourline connector? What is its state?")

    leads = _leads(packet)
    assert live in leads, leads
    assert not set(leads) & set(retired), leads
