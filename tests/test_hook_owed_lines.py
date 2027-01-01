"""The owed standing lines in the session context of the hook, and the token that it keeps (OpenSpec
keep-owed-lines-longer-than-later-leads).

The hook gives up the stance only after the agenda, the map and the upkeep line, and the profiles last. It keeps a token
that names no standing block of which the agent saw only a part, so the service sends that block again. The requests here
are answered by the real recall over a small invented vault; the tests set only the room that the client leaves.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import initialize_vault_state_offline
from hook_requests import answer_requests
from test_domain_profiles import _refresh, _seed_profiles, _set_budgets, _write
from test_native_session_context import (  # noqa: F401
    SESSION,
    _native_mode,
    _packet,
    _prompt,
    _Response,
    _serve,
)
from test_recall_owed_lines import WISHES
from test_working_subject_profiles import ATLAS, ATLAS_SSH, PROFILES, REGISTRY, _clone

from evermatter import commands, unit_corrections, working_set_runtime
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import principal
from evermatter.writer_lease import invoke_command

GOALS = tuple(f"{what} before anything new is built." for what in ("Thicken with roux", "Salt the meat", "Rest the braise"))
#: The parts of a session context in the order in which they give way, once the descriptions of the skills are gone.
#: The skills are here by name.
ORDER = ("agenda", "map", "upkeep", "stance", "skills", "registers", "profiles")


def _shown(text: str, lines: tuple[str, ...]) -> list[str]:
    return [line for line in lines if line in text]


def _fields(message: dict[str, Any]) -> dict[str, Any]:
    """What the token of a packet or a request names."""
    return {name: value for name, value in working_set_runtime.decode_continuity(message["continuity"]).items() if value}


# --------------------------------------------------------------------------- #
# 4.1 The order
# --------------------------------------------------------------------------- #


@pytest.fixture
def long_parts(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """One session context with three lines in each part, except the upkeep, which is one line.

    All lines are equally long: a shorter line of the skills would fit into the room that a cut line of another part leaves.
    """
    parts = {name: [f"- {name:<9} {n}: " + "a line of the session context " * 4 for n in range(3)] for name in ORDER}
    parts["upkeep"] = parts["upkeep"][:1]
    for renderer, name in (
        ("_agenda_in_room", "agenda"), ("_format_stance_block", "stance"), ("_format_map_block", "map"),
        ("_format_domain_registers_block", "registers"), ("_format_domain_profiles_block", "profiles"),
        ("_skill_names_only", "skills"),
    ):
        text = "\n".join(parts[name])
        monkeypatch.setattr(hook, renderer, lambda *_, _text=(text, True) if name == "map" else text, **__: _text)
    monkeypatch.setattr(hook, "_upkeep_lines", lambda packet: parts["upkeep"])
    monkeypatch.setattr(hook, "_map_floor", lambda block: parts["map"][0])
    # The whole block names each skill beside its description, and the descriptions go before every other part.
    monkeypatch.setattr(hook, "_format_skills_block", lambda block: "\n".join([*parts["skills"], "- what a skill does " * 60]))
    return parts


def test_the_stance_gives_way_after_what_the_session_can_get_again(long_parts: dict[str, list[str]]) -> None:
    packet = {
        "map": {"ref": "evermatter://map", "generation": "one"}, "stance": {"state": "ready"}, "skills": {"state": "ready", "items": []},
    }
    whole, *_ = hook._format_session_context(packet, 6000, "", client_max_chars=6000)
    least = {**dict.fromkeys(ORDER, 0), "map": 1}
    seen: set[str] = set()

    for cap in range(len(whole) + 40, 200, -10):
        text, *_ = hook._format_session_context(packet, 6000, "", client_max_chars=cap)
        kept = {name: sum(line in text for line in lines) for name, lines in long_parts.items()}
        cut = [name for name in ORDER if kept[name] < len(long_parts[name])]

        assert len(text) <= cap or not any(kept[name] > least[name] for name in ORDER), cap
        assert (hook._CONTEXT_CUT_LINE in text) == (text != whole), cap
        for name in cut:
            assert all(kept[earlier] == least[earlier] for earlier in ORDER[:ORDER.index(name)]), (cap, name, kept)
        seen.update(cut)

    assert seen == set(ORDER), "each part gave way at some size"


# --------------------------------------------------------------------------- #
# 4.3 and 4.4 The token that the hook keeps
# --------------------------------------------------------------------------- #


class _Session:
    """One chat in a project's folder. `ask` sends a prompt whose client leaves `room` characters for the session context."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], vault: Path, folder: Path) -> None:
        self.monkeypatch, self.capsys, self.folder = monkeypatch, capsys, folder
        self.asked: list[dict[str, Any]] = []
        self.packets: list[dict[str, Any]] = []
        self.render = hook._format_session_context
        #: What runs beside a request, as the client's other entries do.
        self.meanwhile: Callable[[], object] | None = None
        command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")

        def answer(request: Any, timeout: float | None = None) -> _Response:
            self.asked.append(json.loads(request.data.decode("utf-8")))
            with principal.library_scope():
                self.packets.append(json.loads(json.dumps(invoke_command(command, vault, **self.asked[-1]), default=str)))
            if self.meanwhile:
                self.meanwhile()
            return _Response(json.dumps({"success": True, "data": self.packets[-1]}).encode("utf-8"))

        answer_requests(monkeypatch, answer)

    def ask(self, room: int | None = None, *, start: bool = False) -> str:
        """The whole context of one prompt, or of a session start, which sends no token."""
        def render(packet: dict, *args: Any, client_max_chars: int, **_: Any) -> Any:
            return self.render(packet, *args, client_max_chars=client_max_chars if room is None else room)

        self.monkeypatch.setattr(hook, "_format_session_context", render)
        event = {"hook_event_name": "SessionStart", "source": "compact"} if start else {
            "hook_event_name": "UserPromptSubmit", "prompt": "Set the table"}
        self.monkeypatch.setattr(hook.sys, "stdin", io.StringIO(
            json.dumps({**event, "session_id": SESSION, "cwd": str(self.folder)})))
        assert hook.main(["--session-start"] if start else []) == 0
        output = self.capsys.readouterr().out
        return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output.strip() else ""

    def room_where(self, cut: Callable[[str], bool], **changes: Any) -> int:
        """The largest room at which the first packet of this chat, with `changes`, is cut as `cut` says."""
        packet = self.packets[0] | changes
        for room in range(6000, 0, -10):
            if cut(self.render(packet, 6000, "", client_max_chars=room)[0]):
                return room
        raise AssertionError("no room cuts the context like that")

    def forget(self) -> None:
        """Start again: the state of the hook as before the first prompt."""
        for path in sorted((Path(hook._hook_home())).rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        self.asked.clear()


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> _Session:
    vault = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    # The real service compiles each packet on the hook's worker; the deadline is not what these tests measure.
    monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 60.0)
    monkeypatch.setattr(hook, "SESSION_START_BUDGET_SECONDS", 60.0)
    _seed_profiles(vault)
    for page, topics, lines in (("global", "", WISHES), ("cooking", "topics: [cooking]\n", GOALS)):
        body = "".join(f"- [rule] {line} ^line-{n}\n" for n, line in enumerate(lines))
        _write(vault, f"{PROFILES}/{page}.md", f"---\ntype: profile\nstatus: active\n{topics}---\n\n# {page.title()}\n\n{body}")
    _write(vault, REGISTRY, f"projects:\n{ATLAS}")
    _set_budgets(vault)
    initialize_vault_state_offline(vault, source="hook owed lines fixture")
    _refresh(vault)
    working_set_runtime.reset_caches_for_tests()
    return _Session(monkeypatch, capsys, vault, _clone(tmp_path / "atlas", ATLAS_SSH))


CUTS = {
    "the last wish": (lambda text: _shown(text, WISHES) == [*WISHES[:2]], {"stance"}),
    "the last goal": (lambda text: _shown(text, GOALS) == [*GOALS[:2]], {"stance", "domain_profiles"}),
    "nothing": (lambda text: _shown(text, WISHES + GOALS) == [*WISHES, *GOALS], set()),
}


@pytest.mark.parametrize("name", CUTS)
def test_a_block_that_was_shown_in_part_comes_again_whole(chat: _Session, name: str) -> None:
    cut, blocks = CUTS[name]
    assert _shown(chat.ask(), WISHES + GOALS) == [*WISHES, *GOALS]
    room = chat.room_where(cut)
    chat.forget()

    first = chat.ask(room)
    assert cut(first) and "continuity" not in chat.asked[0]
    second = chat.ask()

    gone = {working_set_runtime.ATTESTED_BY_BLOCK[block] for block in blocks}
    sent = _fields(chat.packets[-2])
    assert gone <= {*sent} and _fields(chat.asked[1]) == {name: value for name, value in sent.items() if name not in gone}
    again = chat.packets[-1]
    assert again["map"]["unchanged"] is True, "the map keeps its own rule"
    assert again["stance"]["state"] == ("ready" if "stance" in blocks else "unchanged")
    assert again["domain_profiles"]["profiles"][0]["state"] == ("ready" if "domain_profiles" in blocks else "unchanged")
    assert _shown(second, WISHES) == ([*WISHES] if "stance" in blocks else [])
    assert _shown(second, GOALS) == ([*GOALS] if "domain_profiles" in blocks else [])
    # The second context showed what was missing, so the third request names all of it.
    chat.ask()
    assert chat.packets[-1]["stance"]["state"] == "unchanged"
    assert chat.packets[-1]["domain_profiles"]["profiles"][0]["state"] == "unchanged"


def test_a_cut_list_of_skills_costs_no_wish(chat: _Session) -> None:
    """A vault with many skills never has room for all their names beside a cut stance. Its map was shown, so it does not
    come again and take the same room."""
    chat.ask()
    room = chat.room_where(CUTS["the last wish"][0])
    chat.forget()
    whole = chat.render
    chat.render = lambda *args, **kwargs: (*whole(*args, **kwargs)[:3], False)
    chat.ask(room)
    chat.render = whole
    sent = _fields(chat.packets[-1])

    assert _shown(chat.ask(room), WISHES) == [*WISHES]
    named = _fields(chat.asked[1])
    assert named == {name: value for name, value in sent.items() if name not in ("stance_generation", "skills_generation")}
    assert chat.packets[-1]["map"]["unchanged"] is True


def test_the_context_says_when_a_name_of_a_skill_was_cut() -> None:
    names = {"skill": [f"skill number {n}" for n in range(12)], "collection": [f"collection number {n}" for n in range(15)]}
    packet = {
        "map": {"ref": "evermatter://map", "unchanged": True, "generation": "one"},
        "skills": {"state": "ready", "items": [], "names": names},
        "stance": {"state": "ready", "items": [{"ref": f"page.md#{n}", "text": "Keep the source of a claim. " * 4} for n in range(9)]},
    }
    whole, *_, named = hook._format_session_context(packet, 6000, "one", client_max_chars=6000)
    assert named and "collection number 14" in whole
    text, *_, named = hook._format_session_context(packet, 6000, "one", client_max_chars=len(whole) - 700)
    assert not named and "collection number 14" not in text


def test_a_stance_cut_after_a_compaction_is_no_longer_held(chat: _Session) -> None:
    """The hook's own record of the stance named the generation that the lost part of the chat had shown."""
    chat.ask()
    room = chat.room_where(CUTS["the last wish"][0])

    assert _shown(chat.ask(room, start=True), WISHES) == [*WISHES[:2]] and "continuity" not in chat.asked[-1]
    assert _shown(chat.ask(), WISHES) == [*WISHES]


def _as_printed(chat: _Session, lines: int = 3) -> dict[str, list[str]]:
    """What `--session-profile` prints of the first packet's profiles: the first lines of each, without a reference."""
    reply = {"state": "ready", "about": "Goals.", "profiles": [
        {**entry, "pages": [], "lines": entry["lines"][:lines], "live": len(entry["lines"]), "unreadable": 0}
        for entry in chat.packets[0]["domain_profiles"]["profiles"]]}
    return hook._format_session_profile(reply, hook.HOOK_CONTEXT_MAX_CHARS)[-1]


@pytest.mark.parametrize("cut", [None, "the last wish"], ids=["all fits", "the stance is cut"])
def test_a_profile_that_the_other_entry_printed_counts_as_shown(chat: _Session, cut: str | None) -> None:
    """`--session-profile` prints the profile on its own, and the session start then leaves it out. Its field stays in the
    kept token, or the service would send the profile a third time."""
    chat.ask()
    room = chat.room_where(CUTS[cut][0], domain_profiles=None) if cut else None
    chat.meanwhile = lambda: hook._record_printed_profiles(SESSION, _as_printed(chat))

    started = chat.ask(room, start=True)

    assert _shown(started, WISHES + GOALS) == ([*WISHES[:2]] if cut else [*WISHES])
    sent = _fields(chat.packets[-1])
    chat.meanwhile = None
    again = chat.ask()
    assert "profile_generations" in sent, "the packet itself held the profile"
    assert _fields(chat.asked[-1]) == {name: value for name, value in sent.items() if not cut or name != "stance_generation"}
    assert _shown(again, WISHES + GOALS) == ([*WISHES] if cut else [])


@pytest.mark.parametrize("cut", [None, "the last goal"], ids=["all fits", "the profile is cut"])
def test_a_profile_that_the_other_entry_printed_in_part_is_shown_whole_or_comes_again(chat: _Session, cut: str | None) -> None:
    """One of its three lines was printed. All three counted as delivered, and no later request brought the other two."""
    chat.ask()
    room = chat.room_where(CUTS[cut][0]) if cut else None
    chat.meanwhile = lambda: hook._record_printed_profiles(SESSION, _as_printed(chat, lines=1))

    started = chat.ask(room, start=True)

    assert _shown(started, GOALS) == [*GOALS[:2 if cut else 3]]
    chat.meanwhile = None
    again = chat.ask()
    assert ("profile_generations" in _fields(chat.asked[-1])) is not bool(cut)
    assert _shown(again, GOALS) == ([*GOALS] if cut else [])


def test_a_cap_that_never_fits_shows_the_same_part_each_time_and_asks_no_more_often(chat: _Session) -> None:
    chat.ask()
    # Even beside a map that the agent holds, two of the three goals fit and no wish does.
    room = chat.room_where(lambda text: _shown(text, WISHES + GOALS) == [*GOALS[:2]], map={**chat.packets[0]["map"], "unchanged": True})
    chat.forget()

    contexts = [chat.ask(room) for _ in range(3)]

    assert len(chat.asked) == 3, "one request a prompt, as without a cut"
    for text, packet in zip(contexts, chat.packets[-3:], strict=True):
        shown = _shown(text, WISHES + GOALS)
        assert shown == [*GOALS[:len(shown)]] and len(shown) < len(GOALS) and hook._CONTEXT_CUT_LINE in text
        assert packet["stance"]["state"] == packet["domain_profiles"]["profiles"][0]["state"] == "ready"
        block = text[text.index(hook._SESSION_CONTEXT_HEADER):text.index(hook._CONTEXT_CUT_LINE) + len(hook._CONTEXT_CUT_LINE)]
        assert len(block) <= room
    assert _shown(contexts[1], GOALS) == _shown(contexts[2], GOALS) == [*GOALS[:2]]
    assert not hook._read_activation_value(hook._activation_stance_path(SESSION)), "no record of what it cut"


def test_a_token_that_the_hook_cannot_read_leaves_the_one_before(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # On a busy machine the hook's own deadline would drop a request, and this test counts them.
    monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 60.0)
    packet = _packet(continuity="token-1")
    asked = _serve(monkeypatch, packet)
    _prompt(monkeypatch, capsys)
    items = [{"ref": f"stance.md#r{n}", "text": f"Standing line {n}. " + "It holds in every chat. " * 20} for n in range(8)]
    packet.update(stance={"state": "ready", "generation": "stance-2", "items": items}, continuity="token-2")
    # Room for some of the eight lines beside the skills' names, which stay longer than the stance.
    monkeypatch.setattr(hook, "HOOK_CONTEXT_MAX_CHARS", 5000)

    shown = _prompt(monkeypatch, capsys)
    _prompt(monkeypatch, capsys)

    assert "Standing line 0." in shown and "Standing line 7." not in shown
    assert [body.get("continuity") for body in asked] == [None, "token-1", "token-1"]


# --------------------------------------------------------------------------- #
# The hook's copy of the token
# --------------------------------------------------------------------------- #


def test_the_hook_takes_a_field_out_as_the_service_does() -> None:
    """The hook runs alone, so it names the fields and writes the token a second time."""
    assert hook._STANDING_FIELDS.items() <= working_set_runtime.ATTESTED_BY_BLOCK.items()
    token = working_set_runtime.encode_continuity(
        identity="i" * 16, roles_hash="r" * 16, conventions_hash="c" * 16, generation=3, refs=[], roles=[],
        map_generation="map-1", skills_generation="skills-1", stance_generation="stance-1",
        profile_generations={"köök": "p-1"}, register_generations={"cooking": "r-1"},
    )
    for blocks in ([], *([name] for name in hook._STANDING_FIELDS), [*hook._STANDING_FIELDS]):
        assert hook._token_without(token, blocks) == working_set_runtime.without_attestations(token, blocks), blocks


def test_each_standing_block_is_checked_by_its_own_lines() -> None:
    line = {"ref": "page.md#one", "text": "Keep the source."}
    packet = {
        "stance": {"state": "ready", "generation": "stance-1", "items": [line]},
        "domain_profiles": {"state": "ready", "profiles": [
            {"label": "Depot", "state": "ready", "lines": [line]}, {"label": "Yard", "state": "unchanged"}]},
        "domain_registers": {"state": "ready", "registers": [
            {"label": "Depot", "state": "ready", "keys": [{"registry": "topics", "key": "depot"}]}]},
    }
    texts = {
        "stance": hook._format_stance_block(packet["stance"]),
        "domain_profiles": hook._format_domain_profiles_block(packet["domain_profiles"]),
        "domain_registers": hook._format_domain_registers_block(packet["domain_registers"]),
    }

    assert hook._standing_cut(packet, "\n".join(texts.values()), "") == []
    for missing in texts:
        assert hook._standing_cut(packet, "\n".join(text for name, text in texts.items() if name != missing), "") == [missing]
    assert "stance" not in hook._standing_cut(packet, "", "stance-1"), "the hook's record says that the agent holds it"
    held = {"stance": {"state": "unchanged"}, "domain_registers": {"state": "empty", "registers": []}}
    assert hook._standing_cut(held, "", "") == hook._standing_cut({}, "", "") == []
