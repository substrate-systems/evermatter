"""The user turns of an incident case, shared by both actors and by the judge.

A case gives ``prompt`` (one user turn) or ``turns`` (several, played in order in one session). A turn of
``turns`` is a string, or an object ``{"prompt", "queued"}`` whose ``queued`` message is sent while the agent
is still working on that turn. An optional ``follow_up`` is played after the main session ends, on the same
vault: one turn in one NEW session, or a list with one entry per NEW session, in order, each entry one turn or
a list of turns that the session plays in order. A journey gives ``sessions``, each with its own ``turns``, played
as new sessions in order (``session_plan``).
"""

from __future__ import annotations


def user_turns(case: dict) -> list[str]:
    """The prompt of each turn of the case's main session: its ``turns``, or its one ``prompt``."""
    if "turns" not in case:
        return [case["prompt"]]
    return [turn if isinstance(turn, str) else turn["prompt"] for turn in case["turns"]]


def later_sessions(case: dict) -> list[list[str]]:
    """The turns of each session after the main one, in play order; none when the case has no ``follow_up``."""
    follow_up = case.get("follow_up")
    if follow_up is None:
        return []
    if isinstance(follow_up, str):
        return [[follow_up]]
    return [[entry] if isinstance(entry, str) else list(entry) for entry in follow_up]


def later_label(number: int, count: int) -> str:
    """The ``turn`` that a call of the ``number``-th later session (1-based) carries: ``follow_up`` when the case
    has one later session, as a string ``follow_up`` always had, else ``follow_up <number>``."""
    return "follow_up" if count == 1 else f"follow_up {number}"


def queued_turns(case: dict) -> dict[int, dict]:
    """The queued message of each turn that has one, by the turn's 1-based number."""
    return {
        number: turn["queued"]
        for number, turn in enumerate(case.get("turns", ()), 1)
        if isinstance(turn, dict) and "queued" in turn
    }


def transcript(
    turns: list[str], answers: list[str], queued: dict[int, dict] | None = None
) -> tuple[str, str]:
    """The user turns and the answers as the judge reads them: ``(turn text, answer text)``.

    One turn reads as it always has. Several read numbered, so that a claim made in any turn is judged
    against the turn it answers. A message queued while the agent worked on turn ``n`` follows that turn,
    marked as sent mid-turn, because the judge decides what the person said and when.
    """
    queued = queued or {}
    if len(turns) == 1 and not queued:
        return turns[0], answers[0]

    def turn_text(number: int, turn: str) -> str:
        text = f"[turn {number}] {turn}"
        if number in queued:
            text += f"\n[sent while the agent was working on turn {number}] {queued[number]['text']}"
        return text

    return (
        "\n\n".join(turn_text(n, turn) for n, turn in enumerate(turns, 1)),
        "\n\n".join(f"[answer {n}]\n{answer}" for n, answer in enumerate(answers, 1)),
    )


def session_plan(case: dict) -> list[list[str]]:
    """The user turns of every session a unit plays, in order; each list is one new conversation on the same vault.

    A journey's ``sessions`` give one list each (``journey.py``). Any other case has its main session, then each
    later session of its ``follow_up``.
    """
    if "sessions" in case:
        return [list(session["turns"]) for session in case["sessions"]]
    return [user_turns(case), *later_sessions(case)]
